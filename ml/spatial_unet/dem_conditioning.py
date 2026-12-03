from __future__ import annotations

import argparse
import hashlib
import json
import logging
import math
import os
import tempfile
import time
from collections import deque
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

import geopandas as gpd
import numpy as np
import pyproj
import rasterio
from rasterio.enums import Resampling
from rasterio.features import rasterize
from rasterio.transform import Affine
from rasterio.warp import calculate_default_transform, reproject
from scipy import ndimage
from shapely.geometry import LineString, MultiLineString, Point, Polygon
from shapely.ops import linemerge, substring
from shapely.validation import make_valid

logger = logging.getLogger(__name__)

# D8 pointer convention (WhiteboxTools / ESRI powers of 2):
#   64  128   1
#   32   0    2
#   16   8    4
D8_OFFSETS: Dict[int, Tuple[int, int]] = {
    1: (-1, 1),    # NE
    2: (0, 1),     # E
    4: (1, 1),     # SE
    8: (1, 0),     # S
    16: (1, -1),   # SW
    32: (0, -1),   # W
    64: (-1, -1),  # NW
    128: (-1, 0),  # N
}

# Reverse lookup: if neighbor at (r + dr, c + dc) has pointer code `expected_code`, it flows into (r, c)
REVERSE_D8_NEIGHBORS: List[Tuple[int, int, int]] = [
    (-1, 1, 16),   # NE neighbor flowing SW (16) -> center
    (0, 1, 32),    # E neighbor flowing W (32) -> center
    (1, 1, 64),    # SE neighbor flowing NW (64) -> center
    (1, 0, 128),   # S neighbor flowing N (128) -> center
    (1, -1, 1),    # SW neighbor flowing NE (1) -> center
    (0, -1, 2),    # W neighbor flowing E (2) -> center
    (-1, -1, 4),   # NW neighbor flowing SE (4) -> center
    (-1, 0, 8),    # N neighbor flowing S (8) -> center
]

# Built-in coarse reference centerlines for NER corridors (used only when external OSM/NHIDCL centerlines are absent)
BUILTIN_CORRIDORS: Dict[str, Dict[str, Any]] = {
    "NH-37": {
        "corridor_id": "NH37-IMPHAL-JIRIBAM",
        "road_name": "NH-37 Imphal-Jiribam",
        "coords": [
            [93.940, 24.810],
            [93.880, 24.800],
            [93.810, 24.780],
            [93.680, 24.770],
            [93.640, 24.710],
            [93.590, 24.730],
            [93.530, 24.760],
            [93.430, 24.750],
            [93.350, 24.760],
            [93.280, 24.770],
            [93.120, 24.800],
        ],
    },
    "NH-2": {
        "corridor_id": "NH2-KOHIMA-IMPHAL",
        "road_name": "NH-2 Kohima-Imphal",
        "coords": [
            [94.108, 25.675],  # Kohima
            [94.115, 25.555],  # Viswema / Mao gate approach
            [94.133, 25.495],  # Mao
            [94.088, 25.380],  # Maram
            [94.020, 25.265],  # Senapati
            [93.975, 25.125],  # Kangpokpi
            [93.940, 24.970],  # Sekmai
            [93.936, 24.817],  # Imphal
        ],
    },
}


@dataclass
class DEMConditioningConfig:
    segment_length_m: float = 100.0
    band_edges_m: Tuple[float, float, float, float] = (0.0, 100.0, 300.0, 500.0)
    breach_max_dist_m: float = 150.0
    breach_max_cost_m: float = 15.0
    breach_flat_increment: float = 0.001
    preserve_depression_min_depth_m: float = 5.0
    preserve_depression_min_area_m2: float = 2500.0
    max_allowed_elevation_change_m: float = 25.0
    min_slope_rad: float = math.atan(0.001)
    min_flat_slope_deg: float = 0.05
    tri_radius_m: float = 25.0
    min_valid_upslope_pixels: int = 5
    max_upstream_steps: int = 400
    ditch_parallel_tolerance_m: float = 18.0
    road_barrier_enabled: bool = True
    nodata_value: float = -9999.0
    use_whitebox: bool = True


def select_metric_crs(lon: float, lat: float) -> str:
    zone = int(math.floor((lon + 180.0) / 6.0)) + 1
    epsg = (32600 + zone) if lat >= 0.0 else (32700 + zone)
    return f"EPSG:{epsg}"


def compute_file_fingerprint(paths: Sequence[str | Path]) -> str:
    h = hashlib.sha256()
    for p in sorted(str(x) for x in paths):
        path = Path(p)
        if path.exists() and path.is_file():
            stat = path.stat()
            h.update(f"{path.name}:{stat.st_size}:{int(stat.st_mtime)}".encode("utf-8"))
        else:
            h.update(f"{p}:missing".encode("utf-8"))
    return h.hexdigest()[:16]


def preprocess_dem(
    dem_path: str | Path,
    target_crs: Optional[str] = None,
    nodata_value: float = -9999.0,
) -> Dict[str, Any]:
    dem_path = Path(dem_path)
    if not dem_path.exists():
        raise FileNotFoundError(f"DEM raster not found: {dem_path}")

    with rasterio.open(dem_path) as src:
        src_crs = src.crs
        if src_crs is None:
            raise ValueError(f"DEM {dem_path} has no CRS defined.")
        src_nodata = src.nodata
        src_arr = src.read(1).astype(np.float32)
        src_transform = src.transform
        src_bounds = src.bounds

        if src_crs.is_geographic:
            center_lon = 0.5 * (src_bounds.left + src_bounds.right)
            center_lat = 0.5 * (src_bounds.bottom + src_bounds.top)
            metric_crs = target_crs or select_metric_crs(center_lon, center_lat)
        else:
            metric_crs = target_crs or src_crs.to_string()

        if src_crs.to_string() != metric_crs:
            dst_transform, dst_width, dst_height = calculate_default_transform(
                src_crs, metric_crs, src.width, src.height, *src_bounds
            )
            dst_arr = np.full((dst_height, dst_width), nodata_value, dtype=np.float32)
            reproject(
                source=src_arr,
                destination=dst_arr,
                src_transform=src_transform,
                src_crs=src_crs,
                src_nodata=src_nodata,
                dst_transform=dst_transform,
                dst_crs=metric_crs,
                dst_nodata=nodata_value,
                resampling=Resampling.bilinear,
            )
            dem = dst_arr
            transform = dst_transform
        else:
            dem = src_arr.copy()
            if src_nodata is not None:
                dem[dem == np.float32(src_nodata)] = nodata_value
            transform = src_transform

    valid_mask = np.isfinite(dem) & (dem != np.float32(nodata_value))
    dem = np.where(valid_mask, dem, np.float32(nodata_value))
    cell_x = abs(transform.a)
    cell_y = abs(transform.e)

    # Edge-effect mask: pixels adjacent to nodata or raster border
    eroded_valid = ndimage.binary_erosion(valid_mask, structure=np.ones((3, 3), dtype=bool), border_value=0)
    nodata_boundary_mask = valid_mask & (~eroded_valid)

    return {
        "elevation_m": dem,
        "valid_dem_mask": valid_mask.astype(np.uint8),
        "nodata_boundary_mask": nodata_boundary_mask.astype(np.uint8),
        "transform": transform,
        "crs": metric_crs,
        "source_crs": src_crs.to_string(),
        "cell_width_m": float(cell_x),
        "cell_height_m": float(cell_y),
        "nodata": float(nodata_value),
        "valid_fraction": float(valid_mask.mean()),
    }


def _write_geotiff(
    path: Path,
    array: np.ndarray,
    transform: Affine,
    crs: str,
    nodata: float,
    dtype: str = "float32",
) -> None:
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        height=array.shape[0],
        width=array.shape[1],
        count=1,
        dtype=dtype,
        crs=crs,
        transform=transform,
        nodata=nodata,
    ) as dst:
        dst.write(array.astype(dtype), 1)


def _priority_flood_fill_numpy(dem: np.ndarray, valid_mask: np.ndarray) -> np.ndarray:
    """Pure-NumPy/heapq Priority-Flood depression filling fallback for diagnostics."""
    import heapq

    h, w = dem.shape
    filled = dem.copy()
    visited = np.zeros((h, w), dtype=bool)
    pq: List[Tuple[float, int, int]] = []

    for r in range(h):
        for c in range(w):
            if not valid_mask[r, c]:
                visited[r, c] = True
                continue
            if r == 0 or r == h - 1 or c == 0 or c == w - 1 or not np.all(
                valid_mask[max(0, r - 1) : min(h, r + 2), max(0, c - 1) : min(w, c + 2)]
            ):
                visited[r, c] = True
                heapq.heappush(pq, (float(filled[r, c]), r, c))

    neighbors = [(-1, -1), (-1, 0), (-1, 1), (0, -1), (0, 1), (1, -1), (1, 0), (1, 1)]
    while pq:
        elev, r, c = heapq.heappop(pq)
        for dr, dc in neighbors:
            nr, nc = r + dr, c + dc
            if 0 <= nr < h and 0 <= nc < w and not visited[nr, nc]:
                visited[nr, nc] = True
                if filled[nr, nc] < elev:
                    filled[nr, nc] = elev
                heapq.heappush(pq, (float(filled[nr, nc]), nr, nc))
    return filled


def _breach_depressions_numpy(
    dem: np.ndarray,
    valid_mask: np.ndarray,
    max_dist_px: int = 12,
    flat_increment: float = 0.001,
) -> np.ndarray:
    """
    Lightweight least-cost-style local depression breaching fallback when WhiteboxTools
    binary is unavailable: carves a monotonic path from sink to nearest lower outlet
    within max_dist_px, avoiding large flat fills.
    """
    h, w = dem.shape
    out = dem.copy()
    filled = _priority_flood_fill_numpy(dem, valid_mask)
    sink_depth = np.where(valid_mask, filled - dem, 0.0)
    sinks = np.argwhere(sink_depth > 1e-4)
    if len(sinks) == 0:
        return out

    # Sort deepest sinks first and carve short outlet paths
    depths = sink_depth[sinks[:, 0], sinks[:, 1]]
    order = np.argsort(-depths)
    neighbors = [(-1, -1), (-1, 0), (-1, 1), (0, -1), (0, 1), (1, -1), (1, 0), (1, 1)]

    for idx in order:
        sr, sc = int(sinks[idx, 0]), int(sinks[idx, 1])
        target_elev = out[sr, sc]
        r0 = max(0, sr - max_dist_px)
        r1 = min(h, sr + max_dist_px + 1)
        c0 = max(0, sc - max_dist_px)
        c1 = min(w, sc + max_dist_px + 1)
        patch = out[r0:r1, c0:c1]
        p_valid = valid_mask[r0:r1, c0:c1]
        lower = np.argwhere(p_valid & (patch < target_elev))
        if len(lower) == 0:
            continue
        dists = (lower[:, 0] + r0 - sr) ** 2 + (lower[:, 1] + c0 - sc) ** 2
        best = lower[int(np.argmin(dists))]
        er, ec = int(best[0] + r0), int(best[1] + c0)
        steps = max(abs(er - sr), abs(ec - sc), 1)
        start_e = float(out[sr, sc])
        end_e = float(out[er, ec])
        for s in range(1, steps):
            rr = int(round(sr + (er - sr) * s / steps))
            cc = int(round(sc + (ec - sc) * s / steps))
            if valid_mask[rr, cc]:
                interp = start_e - (start_e - end_e) * (s / steps) - flat_increment * s
                if out[rr, cc] > interp:
                    out[rr, cc] = np.float32(interp)
    return out


def condition_dem(
    dem: np.ndarray,
    valid_mask: np.ndarray,
    transform: Affine,
    crs: str,
    config: DEMConditioningConfig,
    water_mask: Optional[np.ndarray] = None,
) -> Dict[str, Any]:
    """
    Hydrologically condition a DEM using WhiteboxTools breach_depressions_least_cost
    with selective preservation of genuine deep/natural depressions and diagnostics.
    """
    valid_bool = valid_mask.astype(bool)
    cell_m = 0.5 * (abs(transform.a) + abs(transform.e))
    original = dem.copy()

    # Diagnostic 1: Identify closed depressions via priority-flood reference
    flood_ref = _priority_flood_fill_numpy(np.where(valid_bool, original, 0.0), valid_bool)
    raw_dep_depth = np.where(valid_bool, flood_ref - original, 0.0)
    dep_labels, n_deps = ndimage.label(raw_dep_depth > 1e-3)

    preserve_mask = np.zeros_like(valid_bool)
    if water_mask is not None:
        preserve_mask |= water_mask.astype(bool)

    preserved_count = 0
    for lbl in range(1, n_deps + 1):
        comp = dep_labels == lbl
        area_m2 = float(comp.sum()) * (cell_m ** 2)
        max_depth = float(raw_dep_depth[comp].max())
        if max_depth >= config.preserve_depression_min_depth_m and area_m2 >= config.preserve_depression_min_area_m2:
            preserve_mask |= comp
            preserved_count += 1

    engine_used = "numpy_breach_fallback"
    conditioned = None

    if config.use_whitebox:
        try:
            import whitebox

            wbt = whitebox.WhiteboxTools()
            wbt.set_verbose_mode(False)
            with tempfile.TemporaryDirectory() as tmpdir:
                tmp_path = Path(tmpdir)
                in_tif = tmp_path / "dem_in.tif"
                out_tif = tmp_path / "dem_breached.tif"
                _write_geotiff(in_tif, original, transform, crs, config.nodata_value)
                ok = wbt.breach_depressions_least_cost(
                    dem=str(in_tif),
                    output=str(out_tif),
                    dist=max(1, int(round(config.breach_max_dist_m / max(cell_m, 1.0)))),
                    max_cost=config.breach_max_cost_m,
                    min_dist=True,
                    flat_increment=config.breach_flat_increment,
                    fill=False,
                )
                if ok and out_tif.exists():
                    with rasterio.open(out_tif) as src:
                        conditioned = src.read(1).astype(np.float32)
                    engine_used = "whitebox_breach_depressions_least_cost"
        except Exception as exc:
            logger.warning("WhiteboxTools breaching failed (%s); using NumPy fallback.", exc)

    if conditioned is None:
        max_px = max(2, int(round(config.breach_max_dist_m / max(cell_m, 1.0))))
        conditioned = _breach_depressions_numpy(
            np.where(valid_bool, original, 0.0),
            valid_bool,
            max_dist_px=max_px,
            flat_increment=config.breach_flat_increment,
        )

    # Restore preserved natural depressions & enforce physical plausibility cap
    conditioned = np.where(preserve_mask & valid_bool, original, conditioned)
    diff = np.where(valid_bool, conditioned - original, 0.0)
    implausible = valid_bool & (np.abs(diff) > config.max_allowed_elevation_change_m)
    if np.any(implausible):
        logger.warning("Clamping %d pixels exceeding max_allowed_elevation_change_m", int(implausible.sum()))
        conditioned = np.where(
            implausible,
            original + np.clip(diff, -config.max_allowed_elevation_change_m, config.max_allowed_elevation_change_m),
            conditioned,
        )
        diff = np.where(valid_bool, conditioned - original, 0.0)

    conditioned = np.where(valid_bool, conditioned, np.float32(config.nodata_value))
    valid_diff = diff[valid_bool]
    stats = {
        "engine": engine_used,
        "total_depressions_detected": int(n_deps),
        "preserved_natural_depressions": int(preserved_count),
        "modified_pixels": int(np.sum(np.abs(valid_diff) > 1e-4)),
        "mean_elev_diff_m": float(np.mean(valid_diff)) if valid_diff.size else 0.0,
        "min_elev_diff_m": float(np.min(valid_diff)) if valid_diff.size else 0.0,
        "max_elev_diff_m": float(np.max(valid_diff)) if valid_diff.size else 0.0,
    }
    return {
        "conditioned_dem": conditioned.astype(np.float32),
        "elevation_diff_m": np.where(valid_bool, diff, np.float32(config.nodata_value)),
        "diagnostics": stats,
    }


def _dinf_flow_accumulation_numpy(dem: np.ndarray, valid_mask: np.ndarray) -> np.ndarray:
    """
    Tarboton (1997) style D-infinity proportional flow accumulation in NumPy (in pixel units).
    Used when WhiteboxTools d_inf_flow_accumulation is unavailable.
    """
    h, w = dem.shape
    acc = np.where(valid_mask, 1.0, 0.0).astype(np.float64)
    # Sort valid cells from highest elevation to lowest
    valid_rc = np.argwhere(valid_mask)
    elevs = dem[valid_rc[:, 0], valid_rc[:, 1]]
    order = np.argsort(-elevs)

    neighbors = [
        (0, 1, 1.0), (-1, 1, math.sqrt(2.0)), (-1, 0, 1.0), (-1, -1, math.sqrt(2.0)),
        (0, -1, 1.0), (1, -1, math.sqrt(2.0)), (1, 0, 1.0), (1, 1, math.sqrt(2.0)),
    ]

    for idx in order:
        r, c = int(valid_rc[idx, 0]), int(valid_rc[idx, 1])
        z0 = float(dem[r, c])
        slopes = []
        targets = []
        for dr, dc, dist in neighbors:
            nr, nc = r + dr, c + dc
            if 0 <= nr < h and 0 <= nc < w and valid_mask[nr, nc]:
                drop = (z0 - float(dem[nr, nc])) / dist
                if drop > 0.0:
                    slopes.append(drop)
                    targets.append((nr, nc))
        if not slopes:
            continue
        weights = np.array(slopes, dtype=np.float64)
        weights /= weights.sum()
        flow_here = acc[r, c]
        for (nr, nc), wt in zip(targets, weights):
            acc[nr, nc] += flow_here * wt

    return acc.astype(np.float32)


def generate_d8_pointer(
    conditioned_dem: np.ndarray,
    valid_mask: np.ndarray,
    transform: Affine,
    crs: str,
    config: DEMConditioningConfig,
) -> Tuple[np.ndarray, str]:
    """Generate D8 flow pointer using WhiteboxTools d8_pointer or steepest-descent NumPy fallback."""
    valid_bool = valid_mask.astype(bool)
    if config.use_whitebox:
        try:
            import whitebox

            wbt = whitebox.WhiteboxTools()
            wbt.set_verbose_mode(False)
            with tempfile.TemporaryDirectory() as tmpdir:
                tmp_path = Path(tmpdir)
                in_tif = tmp_path / "dem_cond.tif"
                ptr_tif = tmp_path / "d8_ptr.tif"
                _write_geotiff(in_tif, conditioned_dem, transform, crs, config.nodata_value)
                ok = wbt.d8_pointer(dem=str(in_tif), output=str(ptr_tif), esri_pntr=True)
                if ok and ptr_tif.exists():
                    with rasterio.open(ptr_tif) as src:
                        ptr = src.read(1).astype(np.int32)
                    ptr = np.where(valid_bool, ptr, -1)
                    return ptr, "whitebox_d8_pointer_esri"
        except Exception as exc:
            logger.warning("WhiteboxTools d8_pointer failed (%s); using NumPy fallback.", exc)

    h, w = conditioned_dem.shape
    ptr = np.full((h, w), -1, dtype=np.int32)
    cell_x = abs(transform.a)
    cell_y = abs(transform.e)
    diag = math.hypot(cell_x, cell_y)

    step_dists = {
        1: diag, 2: cell_x, 4: diag, 8: cell_y,
        16: diag, 32: cell_x, 64: diag, 128: cell_y,
    }
    for r in range(h):
        for c in range(w):
            if not valid_bool[r, c]:
                continue
            z0 = float(conditioned_dem[r, c])
            best_code = 0
            best_slope = 0.0
            for code, (dr, dc) in D8_OFFSETS.items():
                nr, nc = r + dr, c + dc
                if 0 <= nr < h and 0 <= nc < w and valid_bool[nr, nc]:
                    slope = (z0 - float(conditioned_dem[nr, nc])) / step_dists[code]
                    if slope > best_slope:
                        best_slope = slope
                        best_code = code
            ptr[r, c] = best_code
    return ptr, "numpy_d8_steepest_descent"


def compute_terrain_derivatives(
    conditioned_dem: np.ndarray,
    valid_mask: np.ndarray,
    transform: Affine,
    crs: str,
    config: DEMConditioningConfig,
) -> Dict[str, Any]:
    """
    Compute Float32 terrain derivatives:
      elevation_m, slope_deg, aspect_sin, aspect_cos,
      plan_curvature, profile_curvature, twi, spi, tri, valid_dem_mask
    """
    valid_bool = valid_mask.astype(bool)
    cell_x = abs(transform.a)
    cell_y = abs(transform.e)
    cell_m = 0.5 * (cell_x + cell_y)
    nodata = np.float32(config.nodata_value)

    # Smooth nodata borders via nearest valid neighbor for derivative finite differences, then remask
    dem_work = conditioned_dem.astype(np.float64)
    if not np.all(valid_bool):
        _, nearest_idx = ndimage.distance_transform_edt(~valid_bool, return_indices=True)
        dem_work = dem_work[nearest_idx[0], nearest_idx[1]]

    # Gradients (dz/dy, dz/dx) -> Zevenbergen & Thorne (1987) central differences
    dz_dy, dz_dx = np.gradient(dem_work, cell_y, cell_x)
    slope_rad = np.arctan(np.hypot(dz_dx, dz_dy))
    slope_deg = np.degrees(slope_rad)

    # Aspect: clockwise from North (0 = North, pi/2 = East)
    aspect_rad = np.arctan2(-dz_dx, -dz_dy)
    aspect_rad = np.mod(aspect_rad, 2.0 * math.pi)
    flat_mask = slope_deg < config.min_flat_slope_deg
    aspect_sin = np.where(flat_mask, 0.0, np.sin(aspect_rad))
    aspect_cos = np.where(flat_mask, 0.0, np.cos(aspect_rad))

    # Second derivatives for plan & profile curvature (Zevenbergen & Thorne 1987)
    d2z_dx2 = np.gradient(dz_dx, cell_x, axis=1)
    d2z_dy2 = np.gradient(dz_dy, cell_y, axis=0)
    d2z_dxdy = np.gradient(dz_dx, cell_y, axis=0)

    p = dz_dx ** 2 + dz_dy ** 2
    q = p + 1.0
    eps = 1e-8
    p_safe = np.where(p > eps, p, eps)

    # Profile curvature (rate of change of slope along gradient direction; negative = convex acceleration)
    profile_curv = -(
        d2z_dx2 * (dz_dx ** 2) + 2.0 * d2z_dxdy * dz_dx * dz_dy + d2z_dy2 * (dz_dy ** 2)
    ) / (p_safe * (q ** 1.5))

    # Plan curvature (contour curvature; positive = divergent ridge, negative = convergent hollow)
    plan_curv = -(
        d2z_dx2 * (dz_dy ** 2) - 2.0 * d2z_dxdy * dz_dx * dz_dy + d2z_dy2 * (dz_dx ** 2)
    ) / (p_safe ** 1.5)

    profile_curv = np.where(p > eps, np.clip(profile_curv, -1.0, 1.0), 0.0)
    plan_curv = np.where(p > eps, np.clip(plan_curv, -1.0, 1.0), 0.0)

    # D-infinity flow accumulation -> specific contributing area a = (acc_pixels * cell_area) / cell_width
    dinf_engine = "numpy_dinf_fallback"
    dinf_acc = None
    if config.use_whitebox:
        try:
            import whitebox

            wbt = whitebox.WhiteboxTools()
            wbt.set_verbose_mode(False)
            with tempfile.TemporaryDirectory() as tmpdir:
                tmp_path = Path(tmpdir)
                in_tif = tmp_path / "dem_cond.tif"
                dinf_tif = tmp_path / "dinf_sca.tif"
                _write_geotiff(in_tif, conditioned_dem, transform, crs, config.nodata_value)
                ok = wbt.d_inf_flow_accumulation(
                    i=str(in_tif),
                    output=str(dinf_tif),
                    out_type="Specific Contributing Area",
                )
                if ok and dinf_tif.exists():
                    with rasterio.open(dinf_tif) as src:
                        dinf_acc = src.read(1).astype(np.float64)
                    dinf_engine = "whitebox_d_inf_sca"
        except Exception as exc:
            logger.warning("WhiteboxTools d_inf_flow_accumulation failed (%s); using NumPy fallback.", exc)

    if dinf_acc is None:
        acc_px = _dinf_flow_accumulation_numpy(dem_work, valid_bool).astype(np.float64)
        sca = (acc_px * (cell_x * cell_y)) / max(cell_m, 1e-3)
    else:
        sca = np.where(np.isfinite(dinf_acc) & (dinf_acc > 0), dinf_acc, cell_m)

    sca = np.maximum(sca, cell_m)
    tan_beta = np.tan(np.maximum(slope_rad, config.min_slope_rad))
    twi = np.log(sca / tan_beta)
    spi = np.log(np.maximum(sca * tan_beta, 1e-6))

    # Topographic Ruggedness Index (Riley et al. 1999) over neighborhood defined in metres
    radius_px = max(1, int(round(config.tri_radius_m / max(cell_m, 1e-3))))
    size_px = 2 * radius_px + 1
    mean_z = ndimage.uniform_filter(dem_work, size=size_px, mode="nearest")
    mean_z2 = ndimage.uniform_filter(dem_work ** 2, size=size_px, mode="nearest")
    tri = np.sqrt(np.maximum(mean_z2 - mean_z ** 2, 0.0))

    def _mask_float32(arr: np.ndarray) -> np.ndarray:
        out = np.where(valid_bool & np.isfinite(arr), arr, nodata)
        return out.astype(np.float32)

    return {
        "elevation_m": _mask_float32(dem_work),
        "slope_deg": _mask_float32(slope_deg),
        "aspect_sin": _mask_float32(aspect_sin),
        "aspect_cos": _mask_float32(aspect_cos),
        "plan_curvature": _mask_float32(plan_curv),
        "profile_curvature": _mask_float32(profile_curv),
        "twi": _mask_float32(twi),
        "spi": _mask_float32(spi),
        "tri": _mask_float32(tri),
        "valid_dem_mask": valid_bool.astype(np.uint8),
        "dinf_engine": dinf_engine,
        "tri_neighborhood_m": float(size_px * cell_m),
    }


def segment_road_corridor(
    road_input: Optional[str | Path | gpd.GeoDataFrame] = None,
    corridors: Sequence[str] = ("NH-37", "NH-2"),
    target_crs: Optional[str] = None,
    segment_length_m: float = 100.0,
) -> gpd.GeoDataFrame:
    """
    Load, validate, reproject, and split road centerlines into ~100 m segments
    with stable deterministic segment_id values.
    """
    if isinstance(road_input, gpd.GeoDataFrame):
        gdf = road_input.copy()
    elif road_input is not None and Path(road_input).exists():
        gdf = gpd.read_file(road_input)
    else:
        rows = []
        for key in corridors:
            if key in BUILTIN_CORRIDORS:
                spec = BUILTIN_CORRIDORS[key]
                rows.append(
                    {
                        "corridor_id": spec["corridor_id"],
                        "road_name": spec["road_name"],
                        "geometry": LineString(spec["coords"]),
                    }
                )
        if not rows:
            raise ValueError(f"No valid corridor definitions found for {corridors}")
        gdf = gpd.GeoDataFrame(rows, crs="EPSG:4326")

    if gdf.crs is None:
        gdf = gdf.set_crs("EPSG:4326")

    # Repair invalid geometries safely
    gdf["geometry"] = gdf["geometry"].apply(lambda g: make_valid(g) if g is not None and not g.is_valid else g)
    gdf = gdf[gdf["geometry"].notnull() & (~gdf["geometry"].is_empty)].copy()

    if target_crs is None:
        bounds = gdf.to_crs("EPSG:4326").total_bounds
        target_crs = select_metric_crs(0.5 * (bounds[0] + bounds[2]), 0.5 * (bounds[1] + bounds[3]))

    gdf_m = gdf.to_crs(target_crs)

    records: List[Dict[str, Any]] = []
    for row_idx, row in gdf_m.iterrows():
        geom = row.geometry
        if isinstance(geom, MultiLineString):
            merged = linemerge(geom)
            lines = list(merged.geoms) if isinstance(merged, MultiLineString) else [merged]
        elif isinstance(geom, LineString):
            lines = [geom]
        else:
            continue

        corridor_id = str(row.get("corridor_id", f"CORRIDOR-{row_idx}"))
        road_name = str(row.get("road_name", corridor_id))

        seg_counter = 0
        for line in lines:
            total_len = float(line.length)
            if total_len <= 0.0:
                continue
            n_segs = max(1, int(math.ceil(total_len / segment_length_m)))
            for i in range(n_segs):
                d0 = i * segment_length_m
                d1 = min(total_len, (i + 1) * segment_length_m)
                if d1 - d0 < 1.0 and n_segs > 1:
                    continue
                seg_geom = substring(line, d0, d1)
                if seg_geom.is_empty or seg_geom.length == 0.0:
                    continue
                coords = list(seg_geom.coords)
                dx = coords[-1][0] - coords[0][0]
                dy = coords[-1][1] - coords[0][1]
                bearing = (math.degrees(math.atan2(dx, dy)) + 360.0) % 360.0
                seg_counter += 1
                records.append(
                    {
                        "segment_id": f"{corridor_id}-SEG-{seg_counter:05d}",
                        "corridor_id": corridor_id,
                        "road_name": road_name,
                        "chainage_start_m": round(d0, 2),
                        "chainage_end_m": round(d1, 2),
                        "road_bearing_deg": round(bearing, 2),
                        "geometry": seg_geom,
                    }
                )

    out_gdf = gpd.GeoDataFrame(records, crs=target_crs)
    return out_gdf


def extract_upslope_wedges(
    segments_gdf: gpd.GeoDataFrame,
    d8_pointer: np.ndarray,
    derivatives: Dict[str, np.ndarray],
    transform: Affine,
    config: DEMConditioningConfig,
    bare_soil_raster: Optional[np.ndarray] = None,
    culvert_points: Optional[gpd.GeoDataFrame] = None,
) -> Tuple[List[Dict[str, Any]], np.ndarray]:
    """
    Reverse D8 upstream connectivity tracing per 100 m road segment across three
    distance bands (0-100m, 100-300m, 300-500m), preventing downhill contamination
    and parallel road-ditch infinite traversal.
    """
    h, w = d8_pointer.shape
    dem = derivatives["elevation_m"]
    slope = derivatives["slope_deg"]
    twi = derivatives["twi"]
    spi = derivatives["spi"]
    tri = derivatives["tri"]
    curv = derivatives["plan_curvature"]
    valid_dem = derivatives["valid_dem_mask"].astype(bool)

    cell_x = abs(transform.a)
    cell_y = abs(transform.e)
    cell_area_m2 = cell_x * cell_y

    # Rasterize full road network as barrier/ditch guard
    road_mask = rasterize(
        [(geom, 1) for geom in segments_gdf.geometry if geom is not None and not geom.is_empty],
        out_shape=(h, w),
        transform=transform,
        fill=0,
        all_touched=True,
        dtype=np.uint8,
    ).astype(bool)

    culvert_mask = np.zeros((h, w), dtype=bool)
    if culvert_points is not None and not culvert_points.empty:
        culvert_mask = rasterize(
            [(geom, 1) for geom in culvert_points.geometry if geom is not None and not geom.is_empty],
            out_shape=(h, w),
            transform=transform,
            fill=0,
            all_touched=True,
            dtype=np.uint8,
        ).astype(bool)

    wedge_label_raster = np.zeros((h, w), dtype=np.int32)
    b0, b1, b2, b3 = config.band_edges_m
    results: List[Dict[str, Any]] = []

    for seg_idx, row in segments_gdf.iterrows():
        geom = row.geometry
        seg_mask = rasterize(
            [(geom, 1)],
            out_shape=(h, w),
            transform=transform,
            fill=0,
            all_touched=True,
            dtype=np.uint8,
        ).astype(bool)
        seed_rc = np.argwhere(seg_mask & valid_dem)

        visited = np.zeros((h, w), dtype=bool)
        queue: deque[Tuple[int, int, int]] = deque()
        for r, c in seed_rc:
            visited[r, c] = True
            queue.append((int(r), int(c), 0))

        upslope_cells: List[Tuple[int, int]] = []
        while queue:
            r, c, depth = queue.popleft()
            if depth >= config.max_upstream_steps:
                continue
            z_cur = float(dem[r, c])
            for dr, dc, expected_code in REVERSE_D8_NEIGHBORS:
                nr, nc = r + dr, c + dc
                if not (0 <= nr < h and 0 <= nc < w):
                    continue
                if visited[nr, nc] or not valid_dem[nr, nc]:
                    continue
                if int(d8_pointer[nr, nc]) != expected_code:
                    continue
                # Physical constraint: upstream cell must not be strictly downhill of receiver
                if float(dem[nr, nc]) < z_cur - 0.05:
                    continue
                # Road-bench / ditch trap guard: stop if climbing into another road cell unless culvert
                if config.road_barrier_enabled and road_mask[nr, nc] and not seg_mask[nr, nc] and not culvert_mask[nr, nc]:
                    continue

                visited[nr, nc] = True
                upslope_cells.append((nr, nc))
                queue.append((nr, nc, depth + 1))

        # Compute horizontal metric distance from segment geometry for band assignment
        band_masks = {1: [], 2: [], 3: []}
        all_valid_rc: List[Tuple[int, int]] = []
        for r, c in upslope_cells:
            x, y = rasterio.transform.xy(transform, r, c, offset="center")
            dist_m = float(geom.distance(Point(x, y)))
            if dist_m <= b3:
                all_valid_rc.append((r, c))
                wedge_label_raster[r, c] = int(seg_idx) + 1
                if b0 <= dist_m <= b1:
                    band_masks[1].append((r, c))
                elif b1 < dist_m <= b2:
                    band_masks[2].append((r, c))
                elif b2 < dist_m <= b3:
                    band_masks[3].append((r, c))

        px_count = len(all_valid_rc)
        enough = px_count >= config.min_valid_upslope_pixels

        if px_count > 0:
            rr = np.array([p[0] for p in all_valid_rc], dtype=np.intp)
            cc = np.array([p[1] for p in all_valid_rc], dtype=np.intp)
            s_vals = slope[rr, cc]
            t_vals = twi[rr, cc]
            c_vals = curv[rr, cc]
            e_vals = dem[rr, cc]
            tri_vals = tri[rr, cc]
            spi_vals = spi[rr, cc]

            s_ok = s_vals[s_vals != config.nodata_value]
            t_ok = t_vals[t_vals != config.nodata_value]
            c_ok = c_vals[c_vals != config.nodata_value]
            e_ok = e_vals[e_vals != config.nodata_value]
            tri_ok = tri_vals[tri_vals != config.nodata_value]
            spi_ok = spi_vals[spi_vals != config.nodata_value]

            bs_max = float("nan")
            if bare_soil_raster is not None:
                bs_vals = bare_soil_raster[rr, cc]
                bs_ok = bs_vals[np.isfinite(bs_vals) & (bs_vals != config.nodata_value)]
                if bs_ok.size >= config.min_valid_upslope_pixels:
                    bs_max = float(np.max(bs_ok))

            record: Dict[str, Any] = {
                "segment_id": row["segment_id"],
                "upslope_pixel_count": int(px_count),
                "upslope_area_m2": float(px_count * cell_area_m2),
                "valid_upslope_fraction": float(len(s_ok) / max(px_count, 1)),
                "upslope_slope_p90": float(np.percentile(s_ok, 90)) if enough and s_ok.size else float("nan"),
                "upslope_slope_mean": float(np.mean(s_ok)) if enough and s_ok.size else float("nan"),
                "upslope_twi_p90": float(np.percentile(t_ok, 90)) if enough and t_ok.size else float("nan"),
                "upslope_curv_min": float(np.min(c_ok)) if enough and c_ok.size else float("nan"),
                "upslope_bare_soil_max": bs_max,
                "upslope_elevation_range_m": float(np.max(e_ok) - np.min(e_ok)) if enough and e_ok.size else float("nan"),
                "upslope_tri_mean": float(np.mean(tri_ok)) if enough and tri_ok.size else float("nan"),
                "upslope_spi_p90": float(np.percentile(spi_ok, 90)) if enough and spi_ok.size else float("nan"),
            }
        else:
            record = {
                "segment_id": row["segment_id"],
                "upslope_pixel_count": 0,
                "upslope_area_m2": 0.0,
                "valid_upslope_fraction": 0.0,
                "upslope_slope_p90": float("nan"),
                "upslope_slope_mean": float("nan"),
                "upslope_twi_p90": float("nan"),
                "upslope_curv_min": float("nan"),
                "upslope_bare_soil_max": float("nan"),
                "upslope_elevation_range_m": float("nan"),
                "upslope_tri_mean": float("nan"),
                "upslope_spi_p90": float("nan"),
            }

        for b_idx in (1, 2, 3):
            b_rc = band_masks[b_idx]
            if len(b_rc) >= config.min_valid_upslope_pixels:
                br = np.array([p[0] for p in b_rc], dtype=np.intp)
                bc = np.array([p[1] for p in b_rc], dtype=np.intp)
                bs_vals = slope[br, bc]
                bt_vals = twi[br, bc]
                bs_ok = bs_vals[bs_vals != config.nodata_value]
                bt_ok = bt_vals[bt_vals != config.nodata_value]
                record[f"band{b_idx}_slope_p90"] = float(np.percentile(bs_ok, 90)) if bs_ok.size else float("nan")
                record[f"band{b_idx}_twi_p90"] = float(np.percentile(bt_ok, 90)) if bt_ok.size else float("nan")
            else:
                record[f"band{b_idx}_slope_p90"] = float("nan")
                record[f"band{b_idx}_twi_p90"] = float("nan")

        results.append(record)

    return results, wedge_label_raster


def run_dem_pipeline(
    dem_path: Optional[str | Path],
    output_dir: str | Path,
    road_input: Optional[str | Path] = None,
    corridors: Sequence[str] = ("NH-37", "NH-2"),
    config: Optional[DEMConditioningConfig] = None,
    dry_run: bool = False,
    force_recompute: bool = False,
) -> Dict[str, Any]:
    """End-to-end Stage 1 & Stage 2 execution with manifest & resumable fingerprint check."""
    cfg = config or DEMConditioningConfig()
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = out_dir / "dem_conditioning_manifest.json"

    if dem_path is None or not Path(dem_path).exists():
        report = {
            "status": "BLOCKED_MISSING_DEM" if not dry_run else "DRY_RUN_MISSING_DEM",
            "missing_inputs": ["georeferenced_dem_geotiff"],
            "note": "No standalone georeferenced DEM GeoTIFF found. Landslide4Sense .h5 patches are ungeoreferenced.",
        }
        if not dry_run:
            manifest_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
        return report

    if dry_run:
        with rasterio.open(dem_path) as src:
            return {
                "status": "DRY_RUN_READY",
                "dem_path": str(dem_path),
                "crs": str(src.crs),
                "shape": [src.height, src.width],
                "bounds": list(src.bounds),
            }

    fp = compute_file_fingerprint([dem_path] + ([road_input] if road_input else []))
    cfg_hash = hashlib.sha256(json.dumps(asdict(cfg), sort_keys=True).encode()).hexdigest()[:12]
    if manifest_path.exists() and not force_recompute:
        prev = json.loads(manifest_path.read_text(encoding="utf-8"))
        if prev.get("fingerprint") == fp and prev.get("config_hash") == cfg_hash:
            logger.info("Reusing valid cached DEM conditioning artifacts (%s).", fp)
            return prev

    t0 = time.time()
    prep = preprocess_dem(dem_path, nodata_value=cfg.nodata_value)
    cond = condition_dem(
        prep["elevation_m"], prep["valid_dem_mask"], prep["transform"], prep["crs"], cfg
    )
    derivs = compute_terrain_derivatives(
        cond["conditioned_dem"], prep["valid_dem_mask"], prep["transform"], prep["crs"], cfg
    )
    d8_ptr, d8_engine = generate_d8_pointer(
        cond["conditioned_dem"], prep["valid_dem_mask"], prep["transform"], prep["crs"], cfg
    )

    # Save derivatives as GeoTIFFs
    for key in (
        "elevation_m", "slope_deg", "aspect_sin", "aspect_cos",
        "plan_curvature", "profile_curvature", "twi", "spi", "tri",
    ):
        _write_geotiff(out_dir / f"{key}.tif", derivs[key], prep["transform"], prep["crs"], cfg.nodata_value)
    _write_geotiff(out_dir / "d8_pointer.tif", d8_ptr.astype(np.float32), prep["transform"], prep["crs"], -1.0)
    _write_geotiff(out_dir / "conditioned_dem.tif", cond["conditioned_dem"], prep["transform"], prep["crs"], cfg.nodata_value)

    segments_gdf = segment_road_corridor(
        road_input=road_input, corridors=corridors, target_crs=prep["crs"], segment_length_m=cfg.segment_length_m
    )
    upslope_stats, wedge_raster = extract_upslope_wedges(
        segments_gdf, d8_ptr, derivs, prep["transform"], cfg
    )
    _write_geotiff(out_dir / "upslope_wedges.tif", wedge_raster.astype(np.float32), prep["transform"], prep["crs"], 0.0)

    manifest = {
        "status": "COMPLETED",
        "fingerprint": fp,
        "config_hash": cfg_hash,
        "crs": prep["crs"],
        "source_crs": prep["source_crs"],
        "cell_width_m": prep["cell_width_m"],
        "cell_height_m": prep["cell_height_m"],
        "valid_fraction": prep["valid_fraction"],
        "conditioning_diagnostics": cond["diagnostics"],
        "d8_engine": d8_engine,
        "dinf_engine": derivs["dinf_engine"],
        "segment_count": len(segments_gdf),
        "valid_upslope_segments": sum(1 for r in upslope_stats if r["upslope_pixel_count"] >= cfg.min_valid_upslope_pixels),
        "duration_sec": round(time.time() - t0, 3),
    }
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest


def main() -> None:
    parser = argparse.ArgumentParser(description="Stage 1-2: Hydrological DEM Conditioning & Upslope Wedges")
    parser.add_argument("--config", type=str, default=None, help="Optional JSON config path")
    parser.add_argument("--input", type=str, default=None, help="Path to input DEM GeoTIFF")
    parser.add_argument("--output", type=str, default="checkpoints/dem_derivatives", help="Output directory")
    parser.add_argument("--corridor", type=str, nargs="+", default=["NH-37", "NH-2"], help="Corridors to process")
    parser.add_argument("--road-input", type=str, default=None, help="Optional road centerline GeoJSON/GPKG")
    parser.add_argument("--dry-run", action="store_true", help="Validate inputs without running processing")
    parser.add_argument("--force-recompute", action="store_true", help="Ignore cached manifest")
    parser.add_argument("--verbose", action="store_true", help="Enable verbose logging")
    args = parser.parse_args()

    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO)
    cfg = DEMConditioningConfig()
    if args.config and Path(args.config).exists():
        cfg = DEMConditioningConfig(**json.loads(Path(args.config).read_text(encoding="utf-8")))

    res = run_dem_pipeline(
        dem_path=args.input,
        output_dir=args.output,
        road_input=args.road_input,
        corridors=args.corridor,
        config=cfg,
        dry_run=args.dry_run,
        force_recompute=args.force_recompute,
    )
    print(json.dumps(res, indent=2))


if __name__ == "__main__":
    main()
