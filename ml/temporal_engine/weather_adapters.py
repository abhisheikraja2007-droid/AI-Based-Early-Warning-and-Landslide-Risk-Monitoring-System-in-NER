from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

import numpy as np

from ml.temporal_engine.weather_qc import (
    NormalizedRainfallObs,
    WeatherQCConfig,
    apply_physical_range_and_freshness_qc,
    ensure_utc,
    normalize_rainfall_observation,
)


class IMDAWSAdapter:
    """Validated adapter for authorized IMD AWS/ARG station JSON/CSV records."""

    SOURCE_ID = "IMD_AWS_ARG"
    SOURCE_NAME = "IMD Automatic Weather Station / ARG"

    @staticmethod
    def parse_records(
        records: Sequence[Dict[str, Any]],
        now_utc: Optional[datetime] = None,
        qc_config: Optional[WeatherQCConfig] = None,
    ) -> List[NormalizedRainfallObs]:
        cfg = qc_config or WeatherQCConfig()
        t_now = ensure_utc(now_utc or datetime.now(timezone.utc))
        out: List[NormalizedRainfallObs] = []

        for rec in records:
            obs_ts = ensure_utc(datetime.fromisoformat(str(rec["observation_time"])))
            interval_hours = float(rec.get("interval_hours", 1.0))
            obs = normalize_rainfall_observation(
                source_id=IMDAWSAdapter.SOURCE_ID,
                source_name=IMDAWSAdapter.SOURCE_NAME,
                station_or_cell_id=str(rec["station_id"]),
                timestamp=obs_ts,
                interval_start=obs_ts - timedelta(hours=interval_hours),
                interval_end=obs_ts,
                raw_value=rec.get("rainfall_value"),
                unit=str(rec.get("unit", "mm")),
                lat=float(rec["latitude"]),
                lon=float(rec["longitude"]),
                source_resolution="point_station",
                source_provenance=str(rec.get("source_provenance", "IMD_AWS_API")),
                now_utc=t_now,
            )
            apply_physical_range_and_freshness_qc(obs, cfg)
            out.append(obs)
        return out


class GPMIMERGEarlyAdapter:
    """
    Validated adapter for GPM IMERG Early Run (0.1 deg, 30-min).
    Applies satellite-specific physical bounds (mm/hr rate -> 30-min accumulation)
    without blindly applying station-only stuck-zero rules.
    """

    SOURCE_ID = "GPM_IMERG_EARLY"
    SOURCE_NAME = "NASA GPM IMERG Early Run V07"
    NATIVE_RESOLUTION = "0.1deg (~10km), 30-min"

    @staticmethod
    def parse_records(
        records: Sequence[Dict[str, Any]],
        now_utc: Optional[datetime] = None,
        satellite_freshness_minutes: float = 240.0,
        max_rate_mm_hr: float = 200.0,
    ) -> List[NormalizedRainfallObs]:
        t_now = ensure_utc(now_utc or datetime.now(timezone.utc))
        out: List[NormalizedRainfallObs] = []

        for rec in records:
            obs_ts = ensure_utc(datetime.fromisoformat(str(rec["observation_time"])))
            avail_ts = ensure_utc(datetime.fromisoformat(str(rec.get("available_time", rec["observation_time"]))))
            unit = str(rec.get("unit", "mm/hr")).strip().lower()
            raw_val = rec.get("rainfall_value")

            if raw_val is None or not np.isfinite(raw_val):
                acc_mm = float("nan")
            elif unit in {"mm/hr", "mm/h"}:
                # 30-minute IMERG Early slot accumulation = rate * 0.5h
                acc_mm = float(raw_val) * 0.5
            elif unit in {"mm", "millimeter", "millimeters"}:
                acc_mm = float(raw_val)
            else:
                raise ValueError(f"Unsupported GPM IMERG unit: '{unit}'")

            age_min = (t_now - avail_ts).total_seconds() / 60.0
            status = "VALID"
            reasons: List[str] = []
            if not np.isfinite(acc_mm):
                status = "MISSING_OBSERVATION"
                reasons.append("MISSING_OBSERVATION: non-finite IMERG pixel")
            else:
                if acc_mm < 0.0 or acc_mm > (max_rate_mm_hr * 0.5):
                    status = "PHYSICAL_RANGE_FAILURE"
                    reasons.append(f"PHYSICAL_RANGE_FAILURE: {acc_mm:.2f} mm in 30-min slot")
                if age_min > satellite_freshness_minutes:
                    status = "DATA_STALE" if status == "VALID" else f"{status}|DATA_STALE"
                    reasons.append(f"DATA_STALE: available_time age {age_min:.1f} min > {satellite_freshness_minutes} min")

            out.append(
                NormalizedRainfallObs(
                    source_id=GPMIMERGEarlyAdapter.SOURCE_ID,
                    source_name=GPMIMERGEarlyAdapter.SOURCE_NAME,
                    station_or_cell_id=str(rec.get("cell_id", "IMERG_CELL")),
                    timestamp=obs_ts,
                    interval_start=obs_ts - timedelta(minutes=30),
                    interval_end=obs_ts,
                    rainfall_mm=acc_mm,
                    data_age_minutes=age_min,
                    spatial_coordinates=(float(rec["latitude"]), float(rec["longitude"])),
                    source_resolution=GPMIMERGEarlyAdapter.NATIVE_RESOLUTION,
                    source_provenance=str(rec.get("source_provenance", "NASA_GES_DISC_IMERG_EARLY")),
                    qc_status=status,
                    qc_reasons=reasons,
                    raw_value=raw_val,
                    raw_unit=unit,
                )
            )
        return out
