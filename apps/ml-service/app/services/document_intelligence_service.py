"""
Document Intelligence Service for Smart Climate Engine
Inspects uploaded municipal documents, GeoJSON/KML files, and CSV sensor feeds accurately.
"""
import csv
import json
import os
from io import StringIO
from itertools import chain
from typing import Any, Dict, Iterator, List, Literal, Optional

from pydantic import BaseModel, Field


class DocumentAnalysisRequest(BaseModel):
    filename: str
    original_name: str
    mime_type: Optional[str] = None
    size_bytes: int = 0
    region: Optional[str] = "PCMC Municipal Area"
    content_snippet: Optional[str] = None
    sample_truncated: Optional[bool] = None
    sample_error: Optional[Literal["invalid_utf8", "unreadable"]] = None


class DocumentAnalysisResponse(BaseModel):
    document_type: str
    summary: str
    climate_indicators: Dict[str, Any] = Field(default_factory=dict)
    extracted_features: List[str] = Field(default_factory=list)
    spatial_metadata: Optional[Dict[str, Any]] = None
    rag_indexed: bool = False
    rag_source_id: Optional[str] = None


class _SampleBoundary(Exception):
    """The byte limit was reached, possibly inside a quoted record."""


def _sample_lines(text: str, truncated: bool) -> Iterator[str]:
    for line in StringIO(text, newline=""):
        if truncated and not line.endswith(("\r", "\n")):
            break
        yield line
    if truncated:
        # csv.reader can request several physical lines for a single row.
        # Stop that row without treating the sample boundary as a real EOF.
        raise _SampleBoundary


def _csv_rows(text: str, truncated: bool, delimiter: str) -> Iterator[List[str]]:
    lines = _sample_lines(text, truncated)
    try:
        for first in lines:
            # Only skip blank lines at record boundaries. Quotes and delimiters
            # mark explicit fields, and the reader consumes any continuation lines.
            if not first.strip() and delimiter not in first:
                continue
            yield next(csv.reader(chain((first,), lines), delimiter=delimiter, strict=True))
    except _SampleBoundary:
        return


def _read_csv_sample(text: str, truncated: bool) -> tuple[str, List[str], int]:
    text = text.removeprefix("\ufeff")
    fallback = ("incomplete_header" if truncated else "empty", [], 0)
    result = None
    # A physical line may be only part of a quoted header. Test record
    # widths over the sample and avoid guessing between valid dialects.
    for delimiter in (",", ";", "\t", "|"):
        if delimiter != "," and delimiter not in text:
            continue
        rows = _csv_rows(text, truncated, delimiter)
        try:
            headers = [field.strip() for field in next(rows, [])]
            if not headers or (len(headers) == 1 and delimiter != ","):
                continue
            if not any(headers):
                return "malformed", [], 0
            row_count = 0
            for row in rows:
                if len(row) != len(headers):
                    raise csv.Error("inconsistent record width")
                row_count += 1
        except csv.Error:
            fallback = ("malformed", [], 0)
            continue

        if len(headers) == 1:
            fallback = ("ok", headers, row_count)
        elif result is not None:
            return "ambiguous_dialect", [], 0
        elif delimiter == "|":
            return "unsupported_dialect", [], 0
        else:
            result = ("ok", headers, row_count)
    return result or fallback


class DocumentIntelligenceService:
    def _index_in_rag(self, req: DocumentAnalysisRequest, resp: DocumentAnalysisResponse, snippet: str) -> DocumentAnalysisResponse:
        """Indexes analyzed document summary and readable text snippet into the open-source RAG store."""
        try:
            from .rag_pipeline import get_rag_pipeline

            parts = [
                f"Uploaded Document: {req.original_name}",
                f"Type: {resp.document_type}",
                f"Region: {req.region or 'PCMC Municipal Area'}",
                f"Summary: {resp.summary}",
            ]
            # Avoid indexing raw binary PDF bytes; only include printable text snippets
            if snippet and resp.document_type not in ("pdf_document", "spreadsheet"):
                printable = "".join(ch if ch.isprintable() or ch in "\n\t" else " " for ch in snippet)
                if len(printable.strip()) >= 30:
                    parts.append(f"Content Excerpt:\n{printable[:12000]}")
            rec = get_rag_pipeline().ingest_text(
                text="\n".join(parts),
                title=req.original_name,
                source_type="uploaded_document",
                url=f"upload://{req.original_name}",
                extra_metadata={"region": req.region or "PCMC Municipal Area", "document_type": resp.document_type},
                source_key=f"upload:{req.original_name}",
            )
            resp.rag_indexed = True
            resp.rag_source_id = rec.get("source_id")
        except Exception:
            resp.rag_indexed = False
        return resp

    def analyze_document(self, request: DocumentAnalysisRequest) -> DocumentAnalysisResponse:
        name = request.original_name.lower()
        ext = os.path.splitext(name)[1].lower()
        size_kb = request.size_bytes / 1024
        snippet = request.content_snippet or ""

        if ext in [".geojson", ".json", ".kml"] or "geo" in (request.mime_type or ""):
            resp = self._analyze_geospatial(request, snippet, size_kb)
        elif ext == ".csv" or "csv" in (request.mime_type or "").lower():
            resp = self._analyze_tabular_csv(request, snippet, size_kb)
        elif ext == ".pdf" or "pdf" in (request.mime_type or ""):
            resp = DocumentAnalysisResponse(
                document_type="pdf_document",
                summary=f"PDF document '{request.original_name}' ({size_kb:.1f} KB) registered for {request.region}.",
                climate_indicators={"size_kb": round(size_kb, 1)},
                extracted_features=["Registered PDF Policy/DPR Document"],
            )
        elif ext in [".xlsx", ".xls"] or "spreadsheet" in (request.mime_type or ""):
            resp = DocumentAnalysisResponse(
                document_type="spreadsheet",
                summary=f"Spreadsheet '{request.original_name}' ({size_kb:.1f} KB) registered for {request.region}.",
                climate_indicators={"size_kb": round(size_kb, 1)},
                extracted_features=["Registered Tabular Workbook"],
            )
        else:
            resp = DocumentAnalysisResponse(
                document_type="environmental_asset",
                summary=f"File '{request.original_name}' ({size_kb:.1f} KB) registered for {request.region}.",
                climate_indicators={"size_kb": round(size_kb, 1)},
                extracted_features=["General Document Ingestion"],
            )

        return self._index_in_rag(request, resp, snippet)

    def _analyze_geospatial(self, req: DocumentAnalysisRequest, snippet: str, size_kb: float) -> DocumentAnalysisResponse:
        feature_count = 0
        geom_types = set()

        if snippet:
            try:
                parsed = json.loads(snippet)
                if parsed.get("type") == "FeatureCollection" and isinstance(parsed.get("features"), list):
                    feature_count = len(parsed["features"])
                    for f in parsed["features"]:
                        g = f.get("geometry", {})
                        if g and "type" in g:
                            geom_types.add(g["type"])
            except Exception:
                pass

        geom_str = ", ".join(sorted(geom_types)) if geom_types else "Unparsed geometry"
        summary = (
            f"Spatial file '{req.original_name}' ({size_kb:.1f} KB): {feature_count} parsed features ({geom_str})."
            if feature_count > 0
            else f"Spatial file '{req.original_name}' ({size_kb:.1f} KB) registered for {req.region}."
        )

        return DocumentAnalysisResponse(
            document_type="geospatial_layers",
            summary=summary,
            climate_indicators={
                "feature_count": feature_count,
                "geometry_types": sorted(geom_types),
            },
            extracted_features=[f"{feature_count} Spatial Features"] if feature_count > 0 else ["Spatial Dataset"],
            spatial_metadata={
                "crs": "EPSG:4326",
                "features": feature_count,
                "geometry_types": sorted(geom_types),
            },
        )

    def _analyze_tabular_csv(self, req: DocumentAnalysisRequest, snippet: str, size_kb: float) -> DocumentAnalysisResponse:
        truncated = req.sample_truncated
        if truncated is None:
            # Older gateways only provide the original file size.
            truncated = req.size_bytes > len(snippet.encode("utf-8"))

        if req.sample_error:
            status, headers, row_count = req.sample_error, [], 0
        else:
            status, headers, row_count = _read_csv_sample(snippet, truncated)

        messages = {
            "empty": "Empty CSV file",
            "incomplete_header": "No complete CSV header in the sample",
            "invalid_utf8": "Invalid UTF-8 in CSV sample",
            "unreadable": "Could not read CSV sample",
            "malformed": "Malformed CSV sample",
            "unsupported_dialect": "Unsupported CSV delimiter",
            "ambiguous_dialect": "Ambiguous CSV delimiter in sample",
        }
        features = []
        if status == "ok":
            detail = f"{row_count} sampled rows, columns: {', '.join(headers[:6])}"
            features = [f"{len(headers)} Columns", f"{row_count} Sampled Rows"]
        else:
            detail = messages[status]
        if truncated:
            detail += " (truncated sample)"

        return DocumentAnalysisResponse(
            document_type="hydrological_telemetry",
            summary=f"CSV dataset '{req.original_name}' ({size_kb:.1f} KB): {detail}.",
            climate_indicators={
                "sampled_rows": row_count,
                "columns": headers,
                "sample_truncated": truncated,
                "csv_status": status,
            },
            extracted_features=features,
        )
