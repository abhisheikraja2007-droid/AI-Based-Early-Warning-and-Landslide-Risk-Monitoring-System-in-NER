from __future__ import annotations

import argparse
import hashlib
import json
import logging
import platform
import sys
import time
import urllib.request
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
import rasterio
from rasterio.merge import merge as rio_merge

from ml.spatial_unet.aoi_builder import build_corridor_aois
from ml.spatial_unet.dem_conditioning import compute_file_fingerprint
from ml.spatial_unet.raster_validation import (
    align_raster_to_reference_grid,
    build_reference_grid,
    ingest_gsi_faults,
    validate_raster,
)

logger = logging.getLogger(__name__)


class EEAuthError(RuntimeError):
    """Raised when Google Earth Engine credentials or project authorization are missing."""


@dataclass
class AcquisitionConfig:
    project_id: Optional[str] = None
    corridors: Tuple[str, ...] = ("NH-37", "NH-2")
    buffer_m: float = 3000.0
    dem_source: str = "COPERNICUS/DEM/GLO30"
    s2_start: str = "2025-11-01"
    s2_end: str = "2026-02-28"
    s1_start: str = "2025-11-01"
    s1_end: str = "2026-02-28"
    s1_pass: str = "DESCENDING"
    relative_orbit: Optional[int] = None
    tile_size_m: float = 15000.0
    tile_overlap_m: float = 500.0
    analysis_crs: Optional[str] = None
    analysis_resolution_m: float = 30.0
    output_dir: str = "data"
    s2_cloud_prob_max: float = 40.0
    s1_min_sep_days: int = 6
    s1_max_sep_days: int = 24


def initialize_ee(project_id: Optional[str] = None, max_retries: int = 3) -> Any:
    """
    Initialize Google Earth Engine with exponential backoff for transient quota/network
    errors and immediate fail-fast on missing credentials.
    """
    try:
        import ee
    except ImportError as exc:
        raise EEAuthError("earthengine-api is not installed in the current environment.") from exc

    for attempt in range(max_retries):
        try:
            if project_id:
                ee.Initialize(project=project_id)
            else:
                ee.Initialize()
            return ee
        except Exception as exc:
            msg = str(exc).lower()
            if any(k in msg for k in ("credential", "authorize", "authenticate", "not found", "permission", "invalid_grant", "no project")):
                raise EEAuthError(f"GEE authentication/project error: {exc}") from exc
            if attempt == max_retries - 1:
                raise RuntimeError(f"GEE initialization failed after {max_retries} attempts: {exc}") from exc
            time.sleep(2 ** attempt)
    raise EEAuthError("Unable to initialize Earth Engine.")


def mask_sentinel2_scl_and_cloudprob(
    bands_dn: Dict[str, np.ndarray],
    scl: np.ndarray,
    cloud_prob: Optional[np.ndarray] = None,
    cloud_prob_threshold: float = 40.0,
    scale_factor: float = 0.0001,
) -> Dict[str, Any]:
    """
    Mask Sentinel-2 L2A using Scene Classification Layer (SCL) + optional s2cloudless probability.
    SCL classes masked: 0 (nodata), 1 (saturated/defective), 3 (cloud shadow),
    8 (cloud medium), 9 (cloud high), 10 (thin cirrus).
    Water (SCL == 6) is preserved separately in `water_mask` rather than discarded as cloud.
    Applies reflectance scaling exactly once (guarded against already-scaled [0, 1] inputs).
    """
    invalid_scl = np.isin(scl, [0, 1, 3, 8, 9, 10])
    water_mask = (scl == 6).astype(np.uint8)
    cloud_mask = np.isin(scl, [3, 8, 9, 10])
    if cloud_prob is not None:
        cloud_mask |= cloud_prob > cloud_prob_threshold

    valid_mask = (~invalid_scl) & (~cloud_mask)

    scaled: Dict[str, np.ndarray] = {}
    for bname, arr in bands_dn.items():
        f = arr.astype(np.float32)
        finite = np.isfinite(f)
        # Guard against double scaling: L2A DN > 1.5; surface reflectance is in [0, 1.5]
        needs_scale = np.nanpercentile(f[finite], 95) > 2.0 if np.any(finite) else False
        if needs_scale:
            f = f * np.float32(scale_factor)
        f = np.where(valid_mask & finite, np.clip(f, 0.0, 1.5), np.nan).astype(np.float32)
        scaled[bname] = f

    return {
        "bands": scaled,
        "cloud_mask": cloud_mask.astype(np.uint8),
        "water_mask": water_mask,
        "optical_valid_mask": valid_mask.astype(np.uint8),
        "scaled_once": True,
    }


def derive_s2_dry_indices(
    bands_sr: Dict[str, np.ndarray],
    valid_mask: np.ndarray,
) -> Dict[str, np.ndarray]:
    """Derive ndvi_dry, ndwi_dry, bsi_dry with denominator protection."""
    b2 = bands_sr["B2"]
    b3 = bands_sr["B3"]
    b4 = bands_sr["B4"]
    b8 = bands_sr["B8"]
    b11 = bands_sr["B11"]
    ok = valid_mask.astype(bool) & np.isfinite(b2) & np.isfinite(b3) & np.isfinite(b4) & np.isfinite(b8) & np.isfinite(b11)
    eps = 1e-6

    ndvi = np.where(ok, (b8 - b4) / np.where(np.abs(b8 + b4) > eps, b8 + b4, eps), np.nan)
    ndwi = np.where(ok, (b3 - b8) / np.where(np.abs(b3 + b8) > eps, b3 + b8, eps), np.nan)
    bsi_num = (b11 + b4) - (b8 + b2)
    bsi_den = (b11 + b4) + (b8 + b2)
    bsi = np.where(ok, bsi_num / np.where(np.abs(bsi_den) > eps, bsi_den, eps), np.nan)

    return {
        "ndvi_dry": np.clip(ndvi, -1.0, 1.0).astype(np.float32),
        "ndwi_dry": np.clip(ndwi, -1.0, 1.0).astype(np.float32),
        "bsi_dry": np.clip(bsi, -1.0, 1.0).astype(np.float32),
        "optical_valid_mask": ok.astype(np.uint8),
    }


def select_comparable_s1_passes(
    acquisitions: Sequence[Dict[str, Any]],
    min_sep_days: int = 6,
    max_sep_days: int = 24,
) -> Dict[str, Any]:
    """
    Group Sentinel-1 acquisitions strictly by (orbit_direction, relative_orbit),
    sort by timestamp, and identify comparable consecutive passes without assuming
    a fixed 12-day cadence or mixing ascending/descending orbits.
    """
    groups: Dict[Tuple[str, int], List[Dict[str, Any]]] = {}
    for acq in acquisitions:
        key = (str(acq["orbit_direction"]).upper(), int(acq["relative_orbit"]))
        groups.setdefault(key, []).append(acq)

    comparable_pairs: List[Dict[str, Any]] = []
    missing_gaps: List[Dict[str, Any]] = []
    grouped_sorted: Dict[str, List[Dict[str, Any]]] = {}

    for (orb_dir, rel_orb), items in sorted(groups.items()):
        ordered = sorted(items, key=lambda x: x["timestamp"])
        gkey = f"{orb_dir}_R{rel_orb}"
        grouped_sorted[gkey] = ordered
        for i in range(1, len(ordered)):
            prev_a = ordered[i - 1]
            curr_a = ordered[i]
            dt_prev = datetime.fromisoformat(prev_a["timestamp"]) if isinstance(prev_a["timestamp"], str) else prev_a["timestamp"]
            dt_curr = datetime.fromisoformat(curr_a["timestamp"]) if isinstance(curr_a["timestamp"], str) else curr_a["timestamp"]
            sep_days = (dt_curr - dt_prev).total_seconds() / 86400.0
            pair = {
                "orbit_group": gkey,
                "prev_id": prev_a.get("product_id"),
                "curr_id": curr_a.get("product_id"),
                "separation_days": round(sep_days, 2),
                "comparable": min_sep_days <= sep_days <= max_sep_days,
            }
            if pair["comparable"]:
                comparable_pairs.append(pair)
            else:
                missing_gaps.append(pair)

    return {
        "orbit_groups": grouped_sorted,
        "comparable_pairs": comparable_pairs,
        "temporal_gaps": missing_gaps,
    }


def aggregate_s1_linear_power(db_stack: np.ndarray) -> np.ndarray:
    """
    Correctly aggregate Earth Engine S1 GRD dB backscatter by converting dB -> linear power,
    computing median in linear power, and converting back to dB.
    """
    valid = np.isfinite(db_stack)
    lin = np.where(valid, np.power(10.0, db_stack / 10.0), np.nan)
    med_lin = np.nanmedian(lin, axis=0)
    ok = np.isfinite(med_lin) & (med_lin > 0.0)
    out_db = np.where(ok, 10.0 * np.log10(med_lin), np.nan)
    return out_db.astype(np.float32)


def _download_ee_image_tiled(
    ee_module: Any,
    ee_image: Any,
    tiles: Sequence[Dict[str, Any]],
    out_path: Path,
    crs: str,
    scale_m: float,
    bands: Sequence[str],
    nodata: float = -9999.0,
) -> Path:
    """Download an Earth Engine image per tile via getDownloadURL and mosaic with nodata awareness."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tile_paths: List[Path] = []
    tmp_dir = out_path.parent / "_tiles_tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)

    for tile in tiles:
        t_path = tmp_dir / f"{tile['tile_id']}.tif"
        if not t_path.exists():
            region = ee_module.Geometry.Rectangle(tile["bounds_wgs84"])
            url = ee_image.select(list(bands)).getDownloadURL(
                {
                    "region": region,
                    "crs": crs,
                    "scale": scale_m,
                    "format": "GEO_TIFF",
                }
            )
            urllib.request.urlretrieve(url, t_path)
        tile_paths.append(t_path)

    srcs = [rasterio.open(p) for p in tile_paths]
    try:
        mosaic, out_transform = rio_merge(srcs, nodata=nodata)
        meta = srcs[0].meta.copy()
        meta.update(
            {
                "driver": "GTiff",
                "height": mosaic.shape[1],
                "width": mosaic.shape[2],
                "transform": out_transform,
                "nodata": nodata,
                "tiled": True,
                "compress": "deflate",
            }
        )
        with rasterio.open(out_path, "w", **meta) as dst:
            dst.write(mosaic)
            for idx, bname in enumerate(bands, start=1):
                dst.set_band_description(idx, bname)
    finally:
        for s in srcs:
            s.close()
    return out_path


def run_acquisition_pipeline(
    cfg: AcquisitionConfig,
    dry_run: bool = False,
    force_recompute: bool = False,
    skip_dem: bool = False,
    skip_sentinel2: bool = False,
    skip_sentinel1: bool = False,
    validate_only: bool = False,
) -> Dict[str, Any]:
    """
    Orchestrate Stage 2–12 acquisition, validation, alignment, and manifest generation.
    """
    out_root = Path(cfg.output_dir)
    manifest_path = out_root / "inventory" / "spatial_acquisition_manifest.json"
    manifest_path.parent.mkdir(parents=True, exist_ok=True)

    aoi_bundle = build_corridor_aois(
        parquet_path=out_root / "inventory" / "corridor_spatial_features.parquet",
        corridors=cfg.corridors,
        buffer_m=cfg.buffer_m,
        tile_size_m=cfg.tile_size_m,
        tile_overlap_m=cfg.tile_overlap_m,
        analysis_crs=cfg.analysis_crs,
    )
    analysis_crs = aoi_bundle["analysis_crs"]
    aois = aoi_bundle["aois"]

    # GSI Bhukosh Fault Ingestion (Stage 7)
    gsi_res = ingest_gsi_faults(
        faults_path=out_root / "inventory" / "gsi_faults.geojson",
        target_crs=analysis_crs,
    )

    corridor_summaries = {
        cid: {
            "corridor_id": cid,
            "segment_count": info["segment_count"],
            "area_km2": round(info["area_km2"], 2),
            "buffer_m": info["buffer_m"],
            "source_crs": info["source_crs"],
            "analysis_crs": info["analysis_crs"],
            "tile_count": len(info["tiles"]),
            "bounds_wgs84": info["bounds_wgs84"],
        }
        for cid, info in aois.items()
    }

    if validate_only:
        val_reports: Dict[str, Any] = {}
        for cid, info in aois.items():
            short = info["short_name"].lower()
            dem_p = out_root / "dem" / "copernicus_glo30" / f"{short}_dem_glo30.tif"
            val_reports[f"{short}_dem"] = validate_raster(dem_p, expected_crs=analysis_crs)
        return {
            "status": "VALIDATION_ONLY",
            "corridors": corridor_summaries,
            "gsi_faults": gsi_res["metadata"] | {"status": gsi_res["status"]},
            "raster_validation": val_reports,
        }

    cfg_hash = hashlib.sha256(json.dumps(asdict(cfg), sort_keys=True).encode()).hexdigest()[:16]

    if dry_run:
        ee_status = "AUTHENTICATED"
        try:
            initialize_ee(cfg.project_id)
        except EEAuthError as exc:
            ee_status = f"BLOCKED_MISSING_EE_CREDENTIALS: {exc}"
        return {
            "status": "DRY_RUN",
            "ee_status": ee_status,
            "analysis_crs": analysis_crs,
            "corridors": corridor_summaries,
            "gsi_faults": gsi_res["metadata"] | {"status": gsi_res["status"]},
            "config_hash": cfg_hash,
        }

    # Live Earth Engine execution
    try:
        ee = initialize_ee(cfg.project_id)
    except EEAuthError as exc:
        manifest = {
            "status": "BLOCKED_MISSING_EE_CREDENTIALS",
            "error": str(exc),
            "corridors": corridor_summaries,
            "dem": {
                "source_collection": cfg.dem_source,
                "surface_model": "DSM_not_bare_earth_DTM",
                "vertical_datum": "EGM2008",
                "native_resolution_m": 30.0,
                "hydrological_suitability": "Suitable for 30 m slope/D8/D-inf; DSM canopy/buildings may affect narrow road-bench drainage.",
                "status": "BLOCKED_MISSING_EE_CREDENTIALS",
            },
            "sentinel2": {"collection": "COPERNICUS/S2_SR_HARMONIZED", "status": "BLOCKED_MISSING_EE_CREDENTIALS"},
            "sentinel1": {"collection": "COPERNICUS/S1_GRD", "status": "BLOCKED_MISSING_EE_CREDENTIALS"},
            "geological": gsi_res["metadata"] | {"status": gsi_res["status"]},
            "reproducibility": {
                "python_version": platform.python_version(),
                "ee_project_id": cfg.project_id,
                "config_hash": cfg_hash,
                "created_utc": datetime.now(timezone.utc).isoformat(),
            },
        }
        manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        return manifest

    dem_outputs: Dict[str, Any] = {}
    s2_outputs: Dict[str, Any] = {}
    s1_outputs: Dict[str, Any] = {}

    for cid, info in aois.items():
        short = info["short_name"].lower()
        ref_grid = build_reference_grid(
            tuple(info["bounds_metric"]), resolution_m=cfg.analysis_resolution_m, crs=analysis_crs
        )

        # Stage 3: Copernicus GLO-30 DEM
        if not skip_dem:
            dem_path = out_root / "dem" / "copernicus_glo30" / f"{short}_dem_glo30.tif"
            if force_recompute or not dem_path.exists():
                dem_img = ee.ImageCollection(cfg.dem_source).select("DEM").mosaic()
                _download_ee_image_tiled(
                    ee, dem_img, info["tiles"], dem_path, analysis_crs, cfg.analysis_resolution_m, ["DEM"]
                )
            aligned_dem = out_root / "processed" / "spatial" / "dem" / f"{short}_dem_aligned.tif"
            dem_outputs[cid] = align_raster_to_reference_grid(dem_path, aligned_dem, ref_grid, is_categorical=False)

        # Stage 4: Sentinel-2 L2A Dry-Season Composite
        if not skip_sentinel2:
            s2_path = out_root / "sentinel2" / f"{short}_s2_dry_composite.tif"
            if force_recompute or not s2_path.exists():
                ee_aoi = ee.Geometry.Rectangle(info["bounds_wgs84"])
                s2_col = (
                    ee.ImageCollection("COPERNICUS/S2_SR_HARMONIZED")
                    .filterBounds(ee_aoi)
                    .filterDate(cfg.s2_start, cfg.s2_end)
                    .filter(ee.Filter.lt("CLOUDY_PIXEL_PERCENTAGE", 60))
                )
                def _mask_s2(img):
                    scl = img.select("SCL")
                    valid = scl.neq(0).And(scl.neq(1)).And(scl.neq(3)).And(scl.neq(8)).And(scl.neq(9)).And(scl.neq(10))
                    return img.select(["B2", "B3", "B4", "B8", "B11", "B12"]).multiply(0.0001).updateMask(valid)
                s2_med = s2_col.map(_mask_s2).median()
                _download_ee_image_tiled(
                    ee, s2_med, info["tiles"], s2_path, analysis_crs, cfg.analysis_resolution_m,
                    ["B2", "B3", "B4", "B8", "B11", "B12"]
                )
            s2_outputs[cid] = validate_raster(s2_path, expected_crs=analysis_crs)

        # Stage 5: Sentinel-1 GRD VV/VH Acquisition Inventory
        if not skip_sentinel1:
            ee_aoi = ee.Geometry.Rectangle(info["bounds_wgs84"])
            s1_col = (
                ee.ImageCollection("COPERNICUS/S1_GRD")
                .filterBounds(ee_aoi)
                .filterDate(cfg.s1_start, cfg.s1_end)
                .filter(ee.Filter.eq("instrumentMode", "IW"))
                .filter(ee.Filter.listContains("transmitterReceiverPolarisation", "VV"))
                .filter(ee.Filter.listContains("transmitterReceiverPolarisation", "VH"))
                .filter(ee.Filter.eq("orbitProperties_pass", cfg.s1_pass))
            )
            if cfg.relative_orbit is not None:
                s1_col = s1_col.filter(ee.Filter.eq("relativeOrbitNumber_start", cfg.relative_orbit))
            s1_list = s1_col.aggregate_array("system:index").getInfo()
            s1_outputs[cid] = {"matching_products": s1_list, "count": len(s1_list)}

    manifest = {
        "status": "COMPLETED",
        "corridors": corridor_summaries,
        "dem": {"source": cfg.dem_source, "surface_model": "DSM_not_bare_earth_DTM", "outputs": dem_outputs},
        "sentinel2": {"collection": "COPERNICUS/S2_SR_HARMONIZED", "outputs": s2_outputs},
        "sentinel1": {"collection": "COPERNICUS/S1_GRD", "outputs": s1_outputs},
        "geological": gsi_res["metadata"] | {"status": gsi_res["status"]},
        "reproducibility": {
            "python_version": platform.python_version(),
            "ee_project_id": cfg.project_id,
            "config_hash": cfg_hash,
            "created_utc": datetime.now(timezone.utc).isoformat(),
        },
    }
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest


def main() -> None:
    parser = argparse.ArgumentParser(description="DRISHTI-NER Phase 1 Satellite Data Acquisition")
    parser.add_argument("--project", type=str, default=None, help="Google Earth Engine Project ID")
    parser.add_argument("--corridor", type=str, nargs="+", default=["NH-37", "NH-2"], help="Corridors to acquire")
    parser.add_argument("--buffer-m", type=float, default=3000.0, help="Corridor buffer distance in metres")
    parser.add_argument("--dem-source", type=str, default="COPERNICUS/DEM/GLO30", help="DEM EE collection")
    parser.add_argument("--s2-start", type=str, default="2025-11-01", help="Sentinel-2 start date")
    parser.add_argument("--s2-end", type=str, default="2026-02-28", help="Sentinel-2 end date")
    parser.add_argument("--s1-start", type=str, default="2025-11-01", help="Sentinel-1 start date")
    parser.add_argument("--s1-end", type=str, default="2026-02-28", help="Sentinel-1 end date")
    parser.add_argument("--s1-pass", type=str, default="DESCENDING", choices=["ASCENDING", "DESCENDING"])
    parser.add_argument("--relative-orbit", type=int, default=None, help="Optional Sentinel-1 relative orbit")
    parser.add_argument("--tile-size", type=float, default=15000.0, help="Download tile size in metres")
    parser.add_argument("--analysis-crs", type=str, default=None, help="Override analysis CRS")
    parser.add_argument("--analysis-resolution", type=float, default=30.0, help="Analysis resolution in metres")
    parser.add_argument("--output-dir", type=str, default="data", help="Root output directory")
    parser.add_argument("--dry-run", action="store_true", help="Validate AOIs and GEE auth without downloading")
    parser.add_argument("--force-recompute", action="store_true", help="Redownload existing valid artifacts")
    parser.add_argument("--skip-dem", action="store_true", help="Skip DEM acquisition")
    parser.add_argument("--skip-sentinel2", action="store_true", help="Skip Sentinel-2 acquisition")
    parser.add_argument("--skip-sentinel1", action="store_true", help="Skip Sentinel-1 acquisition")
    parser.add_argument("--validate-only", action="store_true", help="Validate existing downloaded rasters")
    parser.add_argument("--verbose", action="store_true", help="Enable verbose logging")
    args = parser.parse_args()

    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO)
    cfg = AcquisitionConfig(
        project_id=args.project,
        corridors=tuple(args.corridor),
        buffer_m=args.buffer_m,
        dem_source=args.dem_source,
        s2_start=args.s2_start,
        s2_end=args.s2_end,
        s1_start=args.s1_start,
        s1_end=args.s1_end,
        s1_pass=args.s1_pass,
        relative_orbit=args.relative_orbit,
        tile_size_m=args.tile_size,
        analysis_crs=args.analysis_crs,
        analysis_resolution_m=args.analysis_resolution,
        output_dir=args.output_dir,
    )
    res = run_acquisition_pipeline(
        cfg=cfg,
        dry_run=args.dry_run,
        force_recompute=args.force_recompute,
        skip_dem=args.skip_dem,
        skip_sentinel2=args.skip_sentinel2,
        skip_sentinel1=args.skip_sentinel1,
        validate_only=args.validate_only,
    )
    print(json.dumps(res, indent=2))


if __name__ == "__main__":
    main()
