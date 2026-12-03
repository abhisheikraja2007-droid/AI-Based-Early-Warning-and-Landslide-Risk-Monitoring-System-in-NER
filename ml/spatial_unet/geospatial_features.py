from __future__ import annotations

import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import geopandas as gpd
import numpy as np
import pandas as pd
import rasterio
from rasterio.transform import Affine
from shapely.geometry import Point
from shapely.strtree import STRtree

logger = logging.getLogger(__name__)


def compute_sentinel2_indices(
    blue: np.ndarray,
    green: np.ndarray,
    red: np.ndarray,
    nir: np.ndarray,
    swir1: np.ndarray,
    cloud_mask: Optional[np.ndarray] = None,
    valid_mask: Optional[np.ndarray] = None,
    band_resolutions_m: Optional[Dict[str, float]] = None,
) -> Dict[str, Any]:
    """
    Compute dry-season Sentinel-2 spectral indices (NDVI, NDWI, BSI) with explicit
    cloud/validity masking and band-resolution provenance.
    """
    b = blue.astype(np.float32)
    g = green.astype(np.float32)
    r = red.astype(np.float32)
    n = nir.astype(np.float32)
    s1 = swir1.astype(np.float32)

    ok = np.isfinite(b) & np.isfinite(g) & np.isfinite(r) & np.isfinite(n) & np.isfinite(s1)
    if valid_mask is not None:
        ok &= valid_mask.astype(bool)
    c_mask = cloud_mask.astype(bool) if cloud_mask is not None else np.zeros(b.shape, dtype=bool)
    ok &= ~c_mask

    eps = 1e-6
    ndvi = np.where(ok, (n - r) / np.where(np.abs(n + r) > eps, n + r, eps), np.nan)
    ndwi = np.where(ok, (g - n) / np.where(np.abs(g + n) > eps, g + n, eps), np.nan)
    bsi_num = (s1 + r) - (n + b)
    bsi_den = (s1 + r) + (n + b)
    bsi = np.where(ok, bsi_num / np.where(np.abs(bsi_den) > eps, bsi_den, eps), np.nan)

    return {
        "ndvi": np.clip(ndvi, -1.0, 1.0).astype(np.float32),
        "ndwi": np.clip(ndwi, -1.0, 1.0).astype(np.float32),
        "bsi": np.clip(bsi, -1.0, 1.0).astype(np.float32),
        "cloud_mask": c_mask.astype(np.uint8),
        "optical_valid_mask": ok.astype(np.uint8),
        "band_resolutions_m": band_resolutions_m
        or {"B2": 10.0, "B3": 10.0, "B4": 10.0, "B8": 10.0, "B11_resampled_from_20m": 20.0},
    }


def composite_sentinel2_stack(
    scenes: Sequence[Dict[str, Any]],
    cutoff_date: Optional[datetime] = None,
) -> Dict[str, Any]:
    """
    Build a leakage-safe dry-season median composite from Sentinel-2 scenes,
    filtering out scenes acquired after `cutoff_date`.
    """
    filtered = []
    for s in scenes:
        acq_dt = s.get("timestamp")
        if cutoff_date is not None and acq_dt is not None and acq_dt > cutoff_date:
            continue
        filtered.append(s)

    if not filtered:
        return {
            "status": "BLOCKED_MISSING_OPTICAL",
            "missing_inputs": ["sentinel2_dry_season_scenes"],
            "note": "No Sentinel-2 scenes available within temporal cutoff.",
        }

    ndvi_stack, ndwi_stack, bsi_stack, valid_stack = [], [], [], []
    dates = []
    for s in filtered:
        res = compute_sentinel2_indices(
            blue=s["blue"],
            green=s["green"],
            red=s["red"],
            nir=s["nir"],
            swir1=s["swir1"],
            cloud_mask=s.get("cloud_mask"),
            valid_mask=s.get("valid_mask"),
        )
        ndvi_stack.append(res["ndvi"])
        ndwi_stack.append(res["ndwi"])
        bsi_stack.append(res["bsi"])
        valid_stack.append(res["optical_valid_mask"])
        if s.get("timestamp") is not None:
            dates.append(s["timestamp"])

    ndvi_med = np.nanmedian(np.stack(ndvi_stack, axis=0), axis=0).astype(np.float32)
    ndwi_med = np.nanmedian(np.stack(ndwi_stack, axis=0), axis=0).astype(np.float32)
    bsi_med = np.nanmedian(np.stack(bsi_stack, axis=0), axis=0).astype(np.float32)
    obs_count = np.sum(np.stack(valid_stack, axis=0), axis=0).astype(np.int32)
    opt_valid = (obs_count > 0) & np.isfinite(ndvi_med)

    return {
        "status": "COMPLETED",
        "ndvi": ndvi_med,
        "ndwi": ndwi_med,
        "bsi": bsi_med,
        "optical_valid_mask": opt_valid.astype(np.uint8),
        "observation_count": obs_count,
        "composite_date_start": min(dates).isoformat() if dates else None,
        "composite_date_end": max(dates).isoformat() if dates else None,
        "scenes_used": len(filtered),
        "valid_fraction": float(opt_valid.mean()),
    }


def compute_lineament_distance_points(
    points_gdf: gpd.GeoDataFrame,
    faults_gdf: Optional[gpd.GeoDataFrame],
    source_scale: str = "1:250000_coarse_uncertainty",
) -> Tuple[np.ndarray, str]:
    """Compute Euclidean distance (m) from each segment/point to nearest geological fault via STRtree."""
    if faults_gdf is None or faults_gdf.empty:
        return np.full(len(points_gdf), np.nan, dtype=np.float32), "unavailable_missing_faults"

    target_crs = points_gdf.crs
    faults_m = faults_gdf.to_crs(target_crs) if faults_gdf.crs != target_crs else faults_gdf
    geoms = [g for g in faults_m.geometry if g is not None and not g.is_empty]
    if not geoms:
        return np.full(len(points_gdf), np.nan, dtype=np.float32), "unavailable_empty_faults"

    tree = STRtree(geoms)
    dists = np.empty(len(points_gdf), dtype=np.float32)
    for idx, geom in enumerate(points_gdf.geometry):
        nearest_idx = tree.nearest(geom)
        dists[idx] = float(geom.distance(geoms[nearest_idx]))
    return dists, source_scale


def compute_road_proximity_raster(
    shape: Tuple[int, int],
    transform: Affine,
    roads_gdf: gpd.GeoDataFrame,
) -> Tuple[np.ndarray, np.ndarray]:
    """Compute dist_to_road_m and road_cut_proximity = 1 / (dist_to_road_m + 10.0)."""
    from rasterio.features import rasterize
    from scipy import ndimage

    road_px = rasterize(
        [(g, 1) for g in roads_gdf.geometry if g is not None and not g.is_empty],
        out_shape=shape,
        transform=transform,
        fill=0,
        all_touched=True,
        dtype=np.uint8,
    )
    cell_x = abs(transform.a)
    cell_y = abs(transform.e)
    dist_m = ndimage.distance_transform_edt(road_px == 0, sampling=(cell_y, cell_x)).astype(np.float32)
    prox = (1.0 / (dist_m + 10.0)).astype(np.float32)
    return dist_m, prox


def build_corridor_feature_store(
    segments_gdf: gpd.GeoDataFrame,
    upslope_records: List[Dict[str, Any]],
    output_path: str | Path,
    sar_result: Optional[Dict[str, Any]] = None,
    optical_result: Optional[Dict[str, Any]] = None,
    faults_gdf: Optional[gpd.GeoDataFrame] = None,
    transform: Optional[Affine] = None,
    processing_version: str = "phase1_v1.0.0",
    source_manifest: Optional[Dict[str, Any]] = None,
) -> gpd.GeoDataFrame:
    """
    Stage 8: Build and validate `data/inventory/corridor_spatial_features.parquet`.
    One record per 100 m road segment with terrain, band-specific, SAR, optical,
    geological, and quality metadata.
    """
    out_path = Path(output_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    upslope_df = pd.DataFrame(upslope_records)
    merged = segments_gdf.merge(upslope_df, on="segment_id", how="left")

    n = len(merged)
    # SAR segment-level placeholders or sampled stats
    if sar_result and sar_result.get("status") == "COMPLETED" and transform is not None:
        z_vh_arr = sar_result["z_vh"]
        dist_mask = sar_result["sar_disturbance_mask"]
        conf_arr = sar_result["sar_disturbance_confidence"]
        valid_arr = sar_result["sar_valid_mask"]
        obs_arr = sar_result["sar_observation_count"]
        h, w = z_vh_arr.shape

        z_means, z_mins, d_fracs, d_confs, v_fracs, o_cnts = [], [], [], [], [], []
        for geom in merged.geometry:
            cx, cy = geom.centroid.x, geom.centroid.y
            r, c = rasterio.transform.rowcol(transform, cx, cy)
            if 0 <= r < h and 0 <= c < w:
                r0, r1 = max(0, r - 2), min(h, r + 3)
                c0, c1 = max(0, c - 2), min(w, c + 3)
                zv = z_vh_arr[r0:r1, c0:c1]
                zv_ok = zv[np.isfinite(zv)]
                z_means.append(float(np.mean(zv_ok)) if zv_ok.size else float("nan"))
                z_mins.append(float(np.min(zv_ok)) if zv_ok.size else float("nan"))
                d_fracs.append(float(np.mean(dist_mask[r0:r1, c0:c1])))
                d_confs.append(float(np.mean(conf_arr[r0:r1, c0:c1])))
                v_fracs.append(float(np.mean(valid_arr[r0:r1, c0:c1])))
                o_cnts.append(int(np.max(obs_arr[r0:r1, c0:c1])))
            else:
                z_means.append(float("nan"))
                z_mins.append(float("nan"))
                d_fracs.append(float("nan"))
                d_confs.append(float("nan"))
                v_fracs.append(0.0)
                o_cnts.append(0)
        merged["z_vh_mean"] = np.array(z_means, dtype=np.float32)
        merged["z_vh_min"] = np.array(z_mins, dtype=np.float32)
        merged["sar_disturbance_fraction"] = np.array(d_fracs, dtype=np.float32)
        merged["sar_disturbance_confidence"] = np.array(d_confs, dtype=np.float32)
        merged["sar_valid_fraction"] = np.array(v_fracs, dtype=np.float32)
        merged["sar_observation_count"] = np.array(o_cnts, dtype=np.int32)
    else:
        merged["z_vh_mean"] = np.nan
        merged["z_vh_min"] = np.nan
        merged["sar_disturbance_fraction"] = np.nan
        merged["sar_disturbance_confidence"] = np.nan
        merged["sar_valid_fraction"] = 0.0
        merged["sar_observation_count"] = 0

    # Optical segment-level stats
    if optical_result and optical_result.get("status") == "COMPLETED" and transform is not None:
        ndvi_arr = optical_result["ndvi"]
        ndwi_arr = optical_result["ndwi"]
        bsi_arr = optical_result["bsi"]
        opt_valid = optical_result["optical_valid_mask"]
        h, w = ndvi_arr.shape
        n1, n2, b1, bsf, ovf = [], [], [], [], []
        for geom in merged.geometry:
            cx, cy = geom.centroid.x, geom.centroid.y
            r, c = rasterio.transform.rowcol(transform, cx, cy)
            if 0 <= r < h and 0 <= c < w:
                r0, r1 = max(0, r - 2), min(h, r + 3)
                c0, c1 = max(0, c - 2), min(w, c + 3)
                nv = ndvi_arr[r0:r1, c0:c1]
                nw = ndwi_arr[r0:r1, c0:c1]
                bs = bsi_arr[r0:r1, c0:c1]
                nv_ok = nv[np.isfinite(nv)]
                nw_ok = nw[np.isfinite(nw)]
                bs_ok = bs[np.isfinite(bs)]
                n1.append(float(np.mean(nv_ok)) if nv_ok.size else float("nan"))
                n2.append(float(np.mean(nw_ok)) if nw_ok.size else float("nan"))
                b1.append(float(np.mean(bs_ok)) if bs_ok.size else float("nan"))
                bsf.append(float(np.mean(bs_ok > 0.1)) if bs_ok.size else float("nan"))
                ovf.append(float(np.mean(opt_valid[r0:r1, c0:c1])))
            else:
                n1.append(float("nan"))
                n2.append(float("nan"))
                b1.append(float("nan"))
                bsf.append(float("nan"))
                ovf.append(0.0)
        merged["ndvi_mean"] = np.array(n1, dtype=np.float32)
        merged["ndwi_mean"] = np.array(n2, dtype=np.float32)
        merged["bsi_mean"] = np.array(b1, dtype=np.float32)
        merged["bare_soil_fraction"] = np.array(bsf, dtype=np.float32)
        merged["optical_valid_fraction"] = np.array(ovf, dtype=np.float32)
    else:
        merged["ndvi_mean"] = np.nan
        merged["ndwi_mean"] = np.nan
        merged["bsi_mean"] = np.nan
        merged["bare_soil_fraction"] = np.nan
        merged["optical_valid_fraction"] = 0.0

    # Geological & road proximity
    fault_dists, fault_scale = compute_lineament_distance_points(merged, faults_gdf)
    merged["dist_to_fault_m"] = fault_dists
    # At the road centerline itself, distance to road is 0 -> proximity = 1/(0+10) = 0.1
    merged["road_cut_proximity"] = np.float32(0.1)

    # Quality & provenance columns
    merged["dem_valid_fraction"] = merged.get("valid_upslope_fraction", pd.Series(np.zeros(n))).fillna(0.0).astype(np.float32)
    feature_cols = [
        "upslope_slope_p90", "upslope_twi_p90", "z_vh_mean", "ndvi_mean", "dist_to_fault_m"
    ]
    merged["spatial_feature_completeness"] = (
        merged[feature_cols].notnull().mean(axis=1).astype(np.float32)
    )
    merged["processing_version"] = processing_version
    manifest_payload = dict(source_manifest or {})
    manifest_payload["fault_mapping_scale"] = fault_scale
    merged["source_data_manifest"] = json.dumps(manifest_payload, sort_keys=True)

    # Validation checks before writing
    assert merged["segment_id"].is_unique, "Duplicate segment_id values detected!"
    assert merged.geometry.notnull().all() and (~merged.geometry.is_empty).all(), "Invalid geometries detected!"
    numeric_cols = merged.select_dtypes(include=[np.number]).columns
    assert not np.isinf(merged[numeric_cols].to_numpy(dtype=np.float64, na_value=0.0)).any(), "Infinite values detected!"

    merged.to_parquet(out_path, index=False)
    return merged
