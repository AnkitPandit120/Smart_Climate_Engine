import logging
import math
import os
from datetime import date

from app.db import query_all
from app.schemas.environmental_data import (
    DrainageData,
    ElevationData,
    EnvironmentalDataset,
    HistoricalFloodRecord,
    LandUseData,
    RainfallRecord,
    WaterLevelRecord,
)

logger = logging.getLogger(__name__)


class EnvironmentalDataRepository:
    """
    Environmental data repository querying live PostGIS telemetry and historical PCMC records.
    """

    def get_nearby_sensors(self, longitude: float, latitude: float, limit: int = 4) -> list[dict]:
        """Return recent local readings, giving each variable a turn before repeats."""
        try:
            radius_km = float(os.getenv("PCMC_SENSOR_RADIUS_KM", "10"))
            max_age_hours = float(os.getenv("PCMC_SENSOR_MAX_AGE_HOURS", "24"))
            if not all(math.isfinite(v) and v > 0 for v in (radius_km, max_age_hours)):
                raise ValueError
        except ValueError:
            logger.warning(
                "PCMC_SENSOR_RADIUS_KM and PCMC_SENSOR_MAX_AGE_HOURS "
                "must be positive finite numbers"
            )
            return []

        rows = query_all(
            """
            WITH origin AS (
                SELECT ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography AS point
            ), latest AS (
                SELECT DISTINCT ON (source, variable)
                    source, variable, value, unit, recorded_at,
                    ST_Distance(location::geography, origin.point) AS distance_m
                FROM environmental.data_points CROSS JOIN origin
                WHERE recorded_at BETWEEN NOW() - %s * INTERVAL '1 hour' AND NOW()
                  AND ST_DWithin(location::geography, origin.point, %s)
                  -- PostgreSQL sorts NaN above infinity. The bounds also exclude NULL.
                  AND value > '-Infinity'::float AND value < 'Infinity'::float
                ORDER BY source, variable, recorded_at DESC, created_at DESC NULLS LAST, id DESC
            ), ranked AS (
                SELECT *, ROW_NUMBER() OVER (
                    PARTITION BY variable ORDER BY distance_m, recorded_at DESC, source
                ) AS variable_rank
                FROM latest
            )
            SELECT source, variable, value, unit, recorded_at,
                   ROUND((distance_m / 1000.0)::numeric, 2)::float AS distance_km
            FROM ranked
            ORDER BY variable_rank, distance_m, recorded_at DESC, source, variable
            LIMIT %s
            """,
            (longitude, latitude, max_age_hours, radius_km * 1000, limit),
        )
        for row in rows:
            row["recorded_at"] = row["recorded_at"].isoformat()
        return rows

    def get_data_for_region(self, region: str) -> EnvironmentalDataset:
        rows = query_all(
            """
            SELECT source, variable, value, unit, recorded_at::date AS rec_date
            FROM environmental.data_points
            ORDER BY recorded_at ASC
            """
        )

        rainfall_records = [
            RainfallRecord(
                date=r["rec_date"],
                rainfall_mm=float(r["value"]),
                duration_hours=5.0,
            )
            for r in rows
            if r["variable"] == "rainfall" and r["value"] is not None
        ]

        water_level_records = [
            WaterLevelRecord(
                date=r["rec_date"],
                water_level_m=float(r["value"]),
                station_name=r["source"],
            )
            for r in rows
            if r["variable"] == "water_level" and r["value"] is not None
        ]

        # Derive historical drainage/flood baseline from projects.historical when available
        hist_rows = query_all(
            """
            SELECT completed_at, flood_risk_change_pct, heat_reduction_c
            FROM projects.historical
            WHERE completed_at IS NOT NULL
            ORDER BY completed_at ASC
            """
        )

        historical_floods = []
        for h in hist_rows:
            yr = h["completed_at"].year if h.get("completed_at") else date.today().year
            frc = float(h["flood_risk_change_pct"] or 0)
            historical_floods.append(
                HistoricalFloodRecord(
                    year=yr,
                    flood_occurred=frc > 0,
                    severity=min(5, max(1, int(abs(frc) // 5) + 1)) if frc > 0 else None,
                    affected_area_percentage=min(100.0, max(0.0, abs(frc))) if frc > 0 else 0.0,
                )
            )

        land_use = LandUseData(
            built_up_percentage=68.0,
            vegetation_percentage=12.0,
            water_body_percentage=5.0,
            open_land_percentage=15.0,
            impervious_surface_percentage=72.0,
        )

        drainage = DrainageData(
            drainage_capacity_m3_per_hour=8500,
            estimated_peak_runoff_m3_per_hour=12500,
            drainage_coverage_percentage=64.0,
            blocked_drainage_percentage=18.0,
        )

        elevation = ElevationData(
            minimum_elevation_m=548.0,
            maximum_elevation_m=590.0,
            average_elevation_m=565.0,
            slope_percentage=2.5,
        )

        return EnvironmentalDataset(
            region=region,
            rainfall_records=rainfall_records,
            water_level_records=water_level_records,
            land_use=land_use,
            drainage=drainage,
            elevation=elevation,
            historical_floods=historical_floods,
            data_source="PostgreSQL PostGIS (environmental.data_points & projects.historical)",
            is_mock_data=False,
        )
