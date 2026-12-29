import unittest
from unittest.mock import patch

from app.services.document_intelligence_service import DocumentAnalysisRequest, DocumentIntelligenceService


class TestTelemetryCsv(unittest.TestCase):
    def analyze(self, text, **kwargs):
        request = DocumentAnalysisRequest(
            filename="upload.csv",
            original_name="meters.csv",
            content_snippet=text,
            size_bytes=kwargs.pop("size_bytes", len(text.encode("utf-8"))),
            **kwargs,
        )
        service = DocumentIntelligenceService()
        with patch.object(service, "_index_in_rag", side_effect=lambda req, resp, snippet: resp):
            return service.analyze_document(request)

    def test_complete_file_can_end_without_a_newline(self):
        response = self.analyze("station, temperature\nA,25\n\nB,21")
        self.assertEqual(response.document_type, "hydrological_telemetry")
        self.assertEqual(response.climate_indicators["columns"], ["station", "temperature"])
        self.assertEqual(response.climate_indicators["sampled_rows"], 2)
        self.assertIn("2 sampled rows, columns: station, temperature.", response.summary)
        self.assertFalse(response.climate_indicators["sample_truncated"])

    def test_quoted_fields_are_logical_records(self):
        text = '\ufeff"station, name","temp ""C"""\r\n"North\r\nSite",23\r\n'
        result = self.analyze(text).climate_indicators
        self.assertEqual(result["columns"], ["station, name", 'temp "C"'])
        self.assertEqual(result["sampled_rows"], 1)
        self.assertEqual(result["csv_status"], "ok")
        self.assertFalse(result["sample_truncated"])

    def test_single_column_records_distinguish_quotes_from_blank_lines(self):
        for body, count in (
            ("\n \t \n", 0),
            ('""\n', 1),
            ('" "\n', 1),
            ('"\r\n  \r\n"\r\n', 1),
            ('\n""\n  \n" "', 2),
        ):
            with self.subTest(body=body):
                result = self.analyze("station\n" + body).climate_indicators
                self.assertEqual(result["csv_status"], "ok")
                self.assertEqual(result["sampled_rows"], count)

    def test_blank_lines_inside_quotes_and_empty_tab_fields_are_preserved(self):
        result = self.analyze('"site\n  \nname"\tvalue\n\t\n').climate_indicators
        self.assertEqual(result["columns"], ["site\n  \nname", "value"])
        self.assertEqual(result["sampled_rows"], 1)

    def test_truncated_quoted_empty_record_needs_a_terminator(self):
        for tail, count in (('"', 1), ('""', 1), ('""\n', 2), ('" "\r\n"\n', 2)):
            with self.subTest(tail=tail):
                text = "station\n雪\n" + tail
                result = self.analyze(text, size_bytes=len(text.encode()) + 1).climate_indicators
                self.assertEqual(result["csv_status"], "ok")
                self.assertEqual(result["sampled_rows"], count)
                self.assertTrue(result["sample_truncated"])

    def test_delimiters_inside_quotes(self):
        for sep in (",", ";", "\t"):
            with self.subTest(sep=sep):
                text = f'"area{sep}station"{sep}value\n"A{sep}B"{sep}9\n'
                result = self.analyze(text).climate_indicators
                self.assertEqual(result["columns"], [f"area{sep}station", "value"])
                self.assertEqual(result["sampled_rows"], 1)

    def test_multiline_header_is_read_before_choosing_a_delimiter(self):
        response = self.analyze('"station,\nname";value\r\nA;21\r\n')
        self.assertEqual(response.climate_indicators["columns"], ["station,\nname", "value"])
        self.assertEqual(response.climate_indicators["sampled_rows"], 1)

    def test_truncated_sample_only_counts_terminated_records(self):
        for tail in ("", "B,1", '"B\n', '"B\nC",2', '"B\nC",'):
            with self.subTest(tail=tail):
                response = self.analyze("site,temp\r\nA,21\r\n" + tail, sample_truncated=True)
                result = response.climate_indicators
                self.assertEqual(result["sampled_rows"], 1)
                self.assertTrue(result["sample_truncated"])
                self.assertIn("truncated", response.summary.lower())

    def test_older_gateway_can_report_only_the_file_size(self):
        text = "site,temp\n雪,17"
        response = self.analyze(text, size_bytes=len(text.encode()) + 2)
        self.assertEqual(response.climate_indicators["sampled_rows"], 0)
        self.assertTrue(response.climate_indicators["sample_truncated"])

    def test_incomplete_header_never_becomes_a_column(self):
        response = self.analyze('"area\nnumber",tem', sample_truncated=True)
        self.assertEqual(response.climate_indicators["columns"], [])
        self.assertEqual(response.climate_indicators["csv_status"], "incomplete_header")

    def test_invalid_and_empty_samples_do_not_report_columns(self):
        for text, status in [
            ("", "empty"),
            ("\ufeff\r\n\n", "empty"),
            ('site,value\n"bad,1', "malformed"),
            ("site,value\nA,1,2\n", "malformed"),
            ("site|value\nA|1\n", "unsupported_dialect"),
        ]:
            with self.subTest(text=text):
                response = self.analyze(text)
                self.assertEqual(response.climate_indicators["csv_status"], status)
                self.assertEqual(response.climate_indicators["columns"], [])
                self.assertEqual(response.climate_indicators["sampled_rows"], 0)

    def test_ambiguous_sample_does_not_guess_columns(self):
        result = self.analyze("region, code;value\n", sample_truncated=True).climate_indicators
        self.assertEqual(result["csv_status"], "ambiguous_dialect")
        self.assertEqual(result["columns"], [])

    def test_bad_record_before_a_cut_is_still_malformed(self):
        result = self.analyze('area,rate\n"A"x,2\nB,', sample_truncated=True).climate_indicators
        self.assertEqual(result["csv_status"], "malformed")

    def test_gateway_decode_error_is_not_an_empty_file(self):
        response = self.analyze("", sample_error="invalid_utf8", size_bytes=24)
        self.assertEqual(response.climate_indicators["csv_status"], "invalid_utf8")
        self.assertIn("UTF-8", response.summary)
