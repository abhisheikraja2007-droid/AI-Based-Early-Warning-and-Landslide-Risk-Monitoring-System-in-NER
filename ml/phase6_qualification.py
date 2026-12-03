from __future__ import annotations

import hashlib
import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import geopandas as gpd
import numpy as np
import pandas as pd
import xarray as xr
from shapely.strtree import STRtree

from ml.temporal_engine.lead_time_dataset import parse_gsi_date_strict


def _sha256_file(path: Path) -> Optional[str]:
    if not path.exists() or not path.is_file():
        return None
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()[:16]


def generate_phase6_baseline(output_path: str | Path = "data/quality/phase6_baseline.json") -> Dict[str, Any]:
    commit = subprocess.run(["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True).stdout.strip()
    branch = subprocess.run(["git", "branch", "--show-current"], capture_output=True, text=True).stdout.strip()
    segs = gpd.read_parquet("data/inventory/corridor_spatial_features.parquet")
    backtest = json.loads(Path("checkpoints/backtest_2025_report.json").read_text(encoding="utf-8"))

    payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "git_branch": branch,
        "git_commit": commit,
        "spatial_feature_store": {
            "path": "data/inventory/corridor_spatial_features.parquet",
            "row_count": len(segs),
            "crs": segs.crs.to_string(),
            "corridors": segs["corridor_id"].value_counts().to_dict(),
        },
        "artifacts": {
            "champion_model": "checkpoints/landslide_temporal_xgb.json",
            "champion_sha256": _sha256_file(Path("checkpoints/landslide_temporal_xgb.json")),
            "calibrator": "checkpoints/platt_calibrator.json",
            "calibrator_sha256": _sha256_file(Path("checkpoints/platt_calibrator.json")),
        },
        "phase5_backtest_summary": backtest.get("aggregate_metrics"),
        "phase5_verification_status": backtest.get("verification_status"),
    }
    out_p = Path(output_path)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    out_p.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return payload


def build_canonical_gsi_inventory_2018_2025(
    gsi_csv_path: str | Path = "data/inventory/landslide_inventory.csv",
    corridor_parquet_path: str | Path = "data/inventory/corridor_spatial_features.parquet",
    output_parquet: str | Path = "data/inventory/gsi_landslide_inventory_2018_2025.parquet",
    quality_report_path: str | Path = "data/quality/inventory_quality_report.json",
    aoibuffer_m: float = 3000.0,
) -> Dict[str, Any]:
    inv_df = pd.read_csv(gsi_csv_path)
    segs_gdf = gpd.read_parquet(corridor_parquet_path)
    valid_coords = inv_df.dropna(subset=["latitude", "longitude"]).copy()

    parsed = valid_coords["history"].apply(parse_gsi_date_strict)
    valid_coords["parsed_date"] = [p[0] for p in parsed]
    valid_coords["event_time_precision"] = [p[1] for p in parsed]

    # Keep 2018-2025 records (including year-only / month-only / missing dates for audit transparency)
    def _extract_year(row) -> Optional[int]:
        if pd.notna(row["parsed_date"]):
            return int(row["parsed_date"].year)
        h = str(row.get("history", ""))
        for yr in range(2018, 2026):
            if str(yr) in h:
                return yr
        sno = str(row.get("slide_no", ""))
        for yr in range(2018, 2026):
            if f"/{yr}/" in sno:
                return yr
        return None

    valid_coords["inferred_year"] = valid_coords.apply(_extract_year, axis=1)
    g_all = gpd.GeoDataFrame(
        valid_coords,
        geometry=gpd.points_from_xy(valid_coords["longitude"], valid_coords["latitude"]),
        crs="EPSG:4326",
    ).to_crs(segs_gdf.crs)

    seg_geoms = list(segs_gdf.geometry)
    seg_tree = STRtree(seg_geoms)

    rows: List[Dict[str, Any]] = []
    seen_dup_keys: Dict[str, str] = {}
    for idx, row in g_all.iterrows():
        yr = row["inferred_year"]
        if yr is None or not (2018 <= yr <= 2025):
            continue
        nearest_idx = int(seg_tree.nearest(row.geometry))
        dist_m = float(row.geometry.distance(seg_geoms[nearest_idx]))
        if dist_m > aoibuffer_m:
            continue

        seg_row = segs_gdf.iloc[nearest_idx]
        ev_date_str = row["parsed_date"].strftime("%Y-%m-%d") if pd.notna(row["parsed_date"]) else None
        prec = str(row["event_time_precision"])

        dup_key = f"{seg_row['segment_id']}_{ev_date_str or yr}_{round(row['latitude'], 3)}_{round(row['longitude'], 3)}"
        if dup_key in seen_dup_keys:
            dup_group = seen_dup_keys[dup_key]
            ver_status = "DUPLICATE"
        else:
            dup_group = f"CANON_{len(seen_dup_keys) + 1:04d}"
            seen_dup_keys[dup_key] = dup_group
            if prec == "day_exact" and dist_m <= 500.0:
                ver_status = "VERIFIED"
            elif prec == "day_exact" and dist_m <= aoibuffer_m:
                ver_status = "PARTIALLY_VERIFIED"
            else:
                ver_status = "UNVERIFIED"

        rows.append(
            {
                "event_id": f"GSI_{int(row.get('serial_no', idx))}",
                "source_record_id": str(row.get("slide_no", idx)),
                "event_date": ev_date_str,
                "event_year": int(yr),
                "event_time_precision": prec,
                "latitude": float(row["latitude"]),
                "longitude": float(row["longitude"]),
                "geometry": row.geometry,
                "corridor_id": str(seg_row["corridor_id"]),
                "segment_id": str(seg_row["segment_id"]),
                "location_accuracy_m": round(dist_m, 1),
                "landslide_type": f"{row.get('material_involved', 'Unknown')} {row.get('movement_type', 'Slide')}",
                "source_name": "GSI Landslide Inventory",
                "source_reference": str(row.get("history", "")),
                "verification_status": ver_status,
                "duplicate_group_id": dup_group,
            }
        )

    out_gdf = gpd.GeoDataFrame(rows, crs=segs_gdf.crs)
    out_p = Path(output_parquet)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    out_gdf.to_parquet(out_p, index=False)

    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "total_gsi_source_records": int(len(inv_df)),
        "corridor_2018_2025_records": int(len(out_gdf)),
        "canonical_event_count": int(out_gdf["duplicate_group_id"].nunique()) if not out_gdf.empty else 0,
        "verification_breakdown": out_gdf["verification_status"].value_counts().to_dict() if not out_gdf.empty else {},
        "precision_breakdown": out_gdf["event_time_precision"].value_counts().to_dict() if not out_gdf.empty else {},
        "events_by_year": out_gdf["event_year"].value_counts().sort_index().to_dict() if not out_gdf.empty else {},
        "events_by_corridor": out_gdf["corridor_id"].value_counts().to_dict() if not out_gdf.empty else {},
    }
    Path(quality_report_path).write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report


def generate_phase6_quality_and_coverage_reports(
    quality_dir: str | Path = "data/quality",
) -> Dict[str, Any]:
    q_dir = Path(quality_dir)
    q_dir.mkdir(parents=True, exist_ok=True)

    # 1. Acquisition & Spatial Quality
    acq_manifest = json.loads(Path("data/inventory/spatial_acquisition_manifest.json").read_text(encoding="utf-8"))
    segs = gpd.read_parquet("data/processed/corridor_temporal_features.parquet")

    spatial_report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "corridor_segments_total": int(len(segs)),
        "crs": segs.crs.to_string(),
        "dem_status": acq_manifest.get("dem", {}).get("status", "BLOCKED"),
        "sentinel1_status": acq_manifest.get("sentinel1", {}).get("status", "BLOCKED"),
        "sentinel2_status": acq_manifest.get("sentinel2", {}).get("status", "BLOCKED"),
        "gsi_faults_status": acq_manifest.get("geological", {}).get("status", "BLOCKED"),
        "terrain_valid_segment_pct": round(float(segs["upslope_slope_p90"].notna().mean() * 100.0), 2),
        "sar_valid_segment_pct": round(float(segs["z_vh_mean"].notna().mean() * 100.0), 2),
        "qualification_status": "BLOCKED" if segs["upslope_slope_p90"].isna().all() else "PARTIAL",
    }
    (q_dir / "spatial_quality_report.json").write_text(json.dumps(spatial_report, indent=2), encoding="utf-8")
    (q_dir / "acquisition_manifest.json").write_text(json.dumps(acq_manifest, indent=2), encoding="utf-8")

    # 2. Weather Quality Report
    with xr.open_dataset("data/rainfall/RF25_ind2025_rfp25.nc") as ds:
        imd_days = int(ds.sizes["TIME"])
    weather_report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "imd_025_nc_days": imd_days,
        "imd_aws_station_count": 0,
        "gpm_imerg_observation_count": 0,
        "sub_daily_availability_pct": 0.0,
        "api7d_api30d_2025_coverage_pct": round(float(segs["api_7d"].notna().mean() * 100.0), 2),
        "nrt_weather_status": str(segs["weather_status"].iloc[0]),
        "blocked_sources": ["BLOCKED_MISSING_AWS", "BLOCKED_MISSING_IMERG", "BLOCKED_MISSING_GSMAP"],
        "qualification_status": "PARTIAL",
    }
    (q_dir / "weather_quality_report.json").write_text(json.dumps(weather_report, indent=2), encoding="utf-8")

    # 3. Inventory Quality
    inv_report = build_canonical_gsi_inventory_2018_2025()

    # 4. Regional Coverage Report
    corridor_cov = {}
    for cid, grp in segs.groupby("corridor_id"):
        corridor_cov[str(cid)] = {
            "segment_count": int(len(grp)),
            "geometry_valid_pct": 100.0,
            "dem_terrain_pct": round(float(grp["upslope_slope_p90"].notna().mean() * 100.0), 2),
            "sar_disturbance_pct": round(float(grp["z_vh_mean"].notna().mean() * 100.0), 2),
            "imd_2025_api_pct": round(float(grp["api_7d"].notna().mean() * 100.0), 2),
            "sub_daily_rain_pct": 0.0,
            "smap_pct": 0.0,
            "status": "PARTIAL",
        }

    regional = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "qualified_scope": "NH37-IMPHAL-JIRIBAM & NH2-KOHIMA-IMPHAL (geometry & 2025 daily IMD API only)",
        "overall_regional_status": "PARTIAL",
        "corridors": corridor_cov,
        "critical_missing_modalities": [
            "BLOCKED_MISSING_EE_CREDENTIALS (DEM, Sentinel-1, Sentinel-2)",
            "BLOCKED_MISSING_GSI_FAULTS",
            "BLOCKED_MISSING_IMERG",
            "BLOCKED_MISSING_AWS",
            "BLOCKED_MISSING_SMAP",
        ],
    }
    (q_dir / "regional_coverage_report.json").write_text(json.dumps(regional, indent=2), encoding="utf-8")
    return {
        "spatial": spatial_report,
        "weather": weather_report,
        "inventory": inv_report,
        "regional": regional,
    }
