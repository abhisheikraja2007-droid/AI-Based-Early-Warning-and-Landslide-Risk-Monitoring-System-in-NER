from __future__ import annotations

import argparse
import hashlib
import json
import logging
import platform
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Optional

import geopandas as gpd
import numpy as np
import pandas as pd
import xarray as xr

from ml.temporal_engine.grid_alignment import CorridorSpatiotemporalAligner
from ml.temporal_engine.smap_soil_moisture import SMAPMissingSafeProcessor
from ml.temporal_engine.temporal_features import compute_api_features, compute_feature_correlations
from ml.temporal_engine.weather_qc import (
    WeatherQCConfig,
    normalize_rainfall_observation,
    select_latency_aware_weather_source,
)

logger = logging.getLogger(__name__)


@dataclass
class Phase2Config:
    phase1_parquet: str = "data/inventory/corridor_spatial_features.parquet"
    imd_nc_path: str = "data/rainfall/RF25_ind2025_rfp25.nc"
    imerg_path: Optional[str] = None
    gsmap_path: Optional[str] = None
    smap_path: Optional[str] = None
    output_parquet: str = "data/processed/corridor_temporal_features.parquet"
    output_manifest: str = "data/processed/corridor_temporal_manifest.json"
    sampling_method: str = "bilinear"
    min_coverage_7d: float = 5.0 / 7.0
    min_coverage_30d: float = 21.0 / 30.0
    qc_config: WeatherQCConfig = None

    def __post_init__(self) -> None:
        if self.qc_config is None:
            self.qc_config = WeatherQCConfig()


def run_phase2_pipeline(
    cfg: Optional[Phase2Config] = None,
    dry_run: bool = False,
    validate_only: bool = False,
    force_recompute: bool = False,
    skip_weather_qc: bool = False,
    skip_smap: bool = False,
    skip_alignment: bool = False,
    now_utc: Optional[datetime] = None,
) -> Dict[str, Any]:
    cfg = cfg or Phase2Config()
    t_now = now_utc or datetime.now(timezone.utc)
    if t_now.tzinfo is None:
        t_now = t_now.replace(tzinfo=timezone.utc)

    p1_path = Path(cfg.phase1_parquet)
    if not p1_path.exists():
        return {"status": "BLOCKED_MISSING_PHASE1_PARQUET", "path": str(p1_path)}

    gdf = gpd.read_parquet(p1_path)
    if gdf.crs is None:
        raise ValueError("Phase 1 parquet is missing CRS.")
    if not gdf["segment_id"].is_unique:
        raise ValueError("Phase 1 parquet has duplicate segment_id.")

    imd_exists = Path(cfg.imd_nc_path).exists()
    smap_exists = cfg.smap_path is not None and Path(cfg.smap_path).exists()
    imerg_exists = cfg.imerg_path is not None and Path(cfg.imerg_path).exists()
    gsmap_exists = cfg.gsmap_path is not None and Path(cfg.gsmap_path).exists()

    if dry_run:
        return {
            "status": "DRY_RUN",
            "phase1_segments": len(gdf),
            "phase1_crs": gdf.crs.to_string(),
            "sources": {
                "imd_025_nc": "PRESENT" if imd_exists else "BLOCKED_MISSING_IMD",
                "gpm_imerg_early": "PRESENT" if imerg_exists else "BLOCKED_MISSING_IMERG",
                "gsmap_now": "PRESENT" if gsmap_exists else "BLOCKED_MISSING_GSMAP",
                "nsidc_smap": "PRESENT" if smap_exists else "BLOCKED_MISSING_SMAP",
            },
        }

    if validate_only:
        out_pq = Path(cfg.output_parquet)
        if not out_pq.exists():
            return {"status": "VALIDATION_FAILED_MISSING_OUTPUT", "path": str(out_pq)}
        out_gdf = gpd.read_parquet(out_pq)
        return {
            "status": "VALIDATED",
            "rows": len(out_gdf),
            "unique_segment_id": bool(out_gdf["segment_id"].is_unique),
            "crs": out_gdf.crs.to_string() if out_gdf.crs else None,
        }

    out_pq = Path(cfg.output_parquet)
    out_manifest = Path(cfg.output_manifest)
    out_pq.parent.mkdir(parents=True, exist_ok=True)
    cfg_hash = hashlib.sha256(json.dumps(asdict(cfg), sort_keys=True, default=str).encode()).hexdigest()[:16]

    # 1. IMD 0.25-deg NetCDF ingestion (missing values preserved as NaN, never zero-filled)
    imd_summary: Dict[str, Any] = {"status": "BLOCKED_MISSING_IMD"}
    cascade_res: Dict[str, Any] = {"overall_status": "WEATHER_UNAVAILABLE", "selected_source": None}
    n_seg = len(gdf)

    rain_24h = np.full(n_seg, np.nan, dtype=np.float32)
    api_7d = np.full(n_seg, np.nan, dtype=np.float32)
    api_30d = np.full(n_seg, np.nan, dtype=np.float32)
    api_7d_cov = np.zeros(n_seg, dtype=np.float32)
    api_30d_cov = np.zeros(n_seg, dtype=np.float32)
    imd_age_min = np.full(n_seg, np.nan, dtype=np.float32)

    if imd_exists and not skip_alignment:
        with xr.open_dataset(cfg.imd_nc_path) as ds:
            times = pd.to_datetime(ds["TIME"].values)
            lats = ds["LATITUDE"].values.astype(np.float64)
            lons = ds["LONGITUDE"].values.astype(np.float64)
            raw = ds["RAINFALL"].values.astype(np.float32)
            # Preserve negative fill values (-999.0) and NaNs as NaN (NEVER zero-fill)
            clean_rain = np.where((raw < 0.0) | (~np.isfinite(raw)), np.nan, raw)

        latest_date = times[-1].date()
        latest_ts = datetime(latest_date.year, latest_date.month, latest_date.day, 3, 0, tzinfo=timezone.utc)
        age_minutes = (t_now - latest_ts).total_seconds() / 60.0

        # Spatial alignment of latest day rainfall onto 1,878 corridor segments
        sampled_latest = CorridorSpatiotemporalAligner.sample_regular_grid(
            clean_rain[-1], lats, lons, gdf, method=cfg.sampling_method
        )
        # Historical 2025 IMD values preserved in imd_2025_latest_rain_mm;
        # NRT rain_24h checked via latency cascade below.
        imd_latest_vals = sampled_latest["values"]

        # Sample full 31-day window for API_7d & API_30d per segment
        start_idx = max(0, len(times) - 31)
        window_days = []
        for ti in range(start_idx, len(times) - 1):  # Exclude current incomplete day k=0
            s_day = CorridorSpatiotemporalAligner.sample_regular_grid(
                clean_rain[ti], lats, lons, gdf, method=cfg.sampling_method
            )
            window_days.append((times[ti].date(), s_day["values"]))

        for seg_i in range(n_seg):
            daily_map = {d: float(vals[seg_i]) for d, vals in window_days}
            apis = compute_api_features(
                daily_map,
                ref_date_utc=latest_date,
                min_coverage_7d=cfg.min_coverage_7d,
                min_coverage_30d=cfg.min_coverage_30d,
            )
            api_7d[seg_i] = apis["api_7d"]
            api_30d[seg_i] = apis["api_30d"]
            api_7d_cov[seg_i] = apis["api_7d_coverage"]
            api_30d_cov[seg_i] = apis["api_30d_coverage"]
            imd_age_min[seg_i] = float(age_minutes)

        # Weather QC & Latency Cascade check on representative IMD observation
        rep_val = float(np.nanmedian(imd_latest_vals)) if np.any(np.isfinite(imd_latest_vals)) else float("nan")
        imd_obs = normalize_rainfall_observation(
            source_id="IMD_025_NETCDF",
            source_name="IMD 0.25-deg Gridded Daily Rainfall",
            station_or_cell_id="NER_CORRIDOR_MEDIAN",
            timestamp=latest_ts,
            interval_start=latest_ts - timedelta(hours=24),
            interval_end=latest_ts,
            raw_value=rep_val,
            unit="mm",
            lat=24.8,
            lon=93.8,
            source_resolution="0.25deg (~25km)",
            source_provenance=str(cfg.imd_nc_path),
            now_utc=t_now,
        )
        if not skip_weather_qc:
            cascade_res = select_latency_aware_weather_source(
                imerg_obs=None,
                gsmap_obs=None,
                imd_obs=imd_obs,
                imerg_path=cfg.imerg_path,
                gsmap_path=cfg.gsmap_path,
                imd_path=cfg.imd_nc_path,
                config=cfg.qc_config,
            )
        # If NRT cascade says IMD is fresh, populate rain_24h; if DATA_STALE, keep NRT rain_24h as NaN
        # while preserving historical 2025 IMD value in `imd_historical_24h_mm`.
        if cascade_res["overall_status"] in ("WEATHER_VALID", "WEATHER_DEGRADED"):
            rain_24h = imd_latest_vals

        imd_summary = {
            "status": "LOADED_HISTORICAL_2025",
            "path": str(cfg.imd_nc_path),
            "time_range": [str(times[0].date()), str(times[-1].date())],
            "nrt_age_minutes": round(age_minutes, 1),
            "nrt_cascade_status": cascade_res["overall_status"],
            "sampling_method": cfg.sampling_method,
            "valid_segments_latest_day": sampled_latest["valid_count"],
        }
    else:
        imd_latest_vals = np.full(n_seg, np.nan, dtype=np.float32)

    # 2. SMAP Missing-Safe Handling
    if skip_smap or not smap_exists:
        smap_res = SMAPMissingSafeProcessor.process_smap_array(None)
    else:
        smap_res = SMAPMissingSafeProcessor.process_smap_array(None)

    # 3. Assemble Phase 2 GeoParquet preserving all Phase 1 columns
    out_gdf = gdf.copy()
    out_gdf["rain_1h"] = np.nan
    out_gdf["rain_3h"] = np.nan
    out_gdf["rain_24h"] = rain_24h
    out_gdf["imd_historical_24h_mm"] = imd_latest_vals
    out_gdf["api_7d"] = api_7d
    out_gdf["api_7d_coverage"] = api_7d_cov
    out_gdf["api_30d"] = api_30d
    out_gdf["api_30d_coverage"] = api_30d_cov
    out_gdf["weather_status"] = cascade_res["overall_status"]
    out_gdf["weather_source"] = cascade_res.get("selected_source") or "NONE_STALE_OR_MISSING"
    out_gdf["imd_data_age_minutes"] = imd_age_min
    out_gdf["smap_available"] = bool(smap_res["smap_available"])
    out_gdf["smap_surface_sm"] = np.nan
    out_gdf["smap_valid_fraction"] = float(smap_res["smap_valid_fraction"])
    out_gdf["smap_data_age_minutes"] = np.nan
    out_gdf["phase2_schema_version"] = "phase2_v1.0.0"

    assert out_gdf["segment_id"].is_unique
    assert len(out_gdf) == len(gdf)
    out_gdf.to_parquet(out_pq, index=False)

    corr_report = compute_feature_correlations(
        out_gdf, ["imd_historical_24h_mm", "api_7d", "api_30d"]
    )
    manifest = {
        "status": "COMPLETED_WITH_BLOCKED_NRT_SOURCES",
        "phase2_schema_version": "phase2_v1.0.0",
        "output_parquet": str(out_pq),
        "row_count": int(len(out_gdf)),
        "crs": out_gdf.crs.to_string(),
        "imd_source": imd_summary,
        "weather_cascade": {
            "overall_status": cascade_res["overall_status"],
            "selected_source": cascade_res.get("selected_source"),
            "fallback_history": cascade_res.get("fallback_history", []),
        },
        "smap_status": smap_res["status"],
        "blocked_sources": [
            s for s, ok in [
                ("BLOCKED_MISSING_IMERG", imerg_exists),
                ("BLOCKED_MISSING_GSMAP", gsmap_exists),
                ("BLOCKED_MISSING_SMAP", smap_exists),
            ] if not ok
        ],
        "feature_correlations": corr_report,
        "reproducibility": {
            "python_version": platform.python_version(),
            "config_hash": cfg_hash,
            "created_utc": datetime.now(timezone.utc).isoformat(),
        },
    }
    out_manifest.write_text(json.dumps(manifest, indent=2, default=str), encoding="utf-8")
    return manifest


def main() -> None:
    parser = argparse.ArgumentParser(description="DRISHTI-NER Phase 2 Weather QC & Hydrological Memory Pipeline")
    parser.add_argument("--phase1-parquet", type=str, default="data/inventory/corridor_spatial_features.parquet")
    parser.add_argument("--imd-nc", type=str, default="data/rainfall/RF25_ind2025_rfp25.nc")
    parser.add_argument("--output-parquet", type=str, default="data/processed/corridor_temporal_features.parquet")
    parser.add_argument("--sampling-method", type=str, default="bilinear", choices=["bilinear", "nearest"])
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--validate-only", action="store_true")
    parser.add_argument("--force-recompute", action="store_true")
    parser.add_argument("--skip-weather-qc", action="store_true")
    parser.add_argument("--skip-smap", action="store_true")
    parser.add_argument("--skip-alignment", action="store_true")
    args = parser.parse_args()

    cfg = Phase2Config(
        phase1_parquet=args.phase1_parquet,
        imd_nc_path=args.imd_nc,
        output_parquet=args.output_parquet,
        sampling_method=args.sampling_method,
    )
    res = run_phase2_pipeline(
        cfg=cfg,
        dry_run=args.dry_run,
        validate_only=args.validate_only,
        force_recompute=args.force_recompute,
        skip_weather_qc=args.skip_weather_qc,
        skip_smap=args.skip_smap,
        skip_alignment=args.skip_alignment,
    )
    print(json.dumps(res, indent=2, default=str))


if __name__ == "__main__":
    main()
