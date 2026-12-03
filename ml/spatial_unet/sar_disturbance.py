from __future__ import annotations

import argparse
import json
import logging
import math
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
from scipy import ndimage

logger = logging.getLogger(__name__)


@dataclass
class SARAcquisition:
    acquisition_id: str
    timestamp: datetime
    orbit_direction: str  # "ASCENDING" or "DESCENDING"
    relative_orbit: int
    vh: np.ndarray
    vv: Optional[np.ndarray] = None
    valid_mask: Optional[np.ndarray] = None
    unit: str = "linear_power"  # "linear_power" or "db"
    product_level: str = "terrain_flattened_gamma0"
    nominal_incidence_deg: Optional[np.ndarray] = None
    azimuth_deg: Optional[float] = None
    has_orbital_state_vectors: bool = False


@dataclass
class SARDisturbanceConfig:
    forest_ring_radius_m: float = 1000.0
    pixel_size_m: float = 10.0
    min_reference_pixels: int = 50
    min_sigma_db: float = 0.25
    min_sigma_linear: float = 1e-4
    z_vh_threshold: float = -2.5
    consecutive_passes_required: int = 2
    rolling_window_days: int = 24
    speckle_filter_size: int = 3
    layover_lia_min_deg: float = 5.0
    shadow_lia_max_deg: float = 85.0
    statistical_domain: str = "db"  # "db" or "linear_power"
    nodata_value: float = -9999.0


def to_db(arr: np.ndarray, valid_mask: np.ndarray) -> np.ndarray:
    out = np.full_like(arr, np.nan, dtype=np.float32)
    ok = valid_mask & np.isfinite(arr) & (arr > 0.0)
    out[ok] = (10.0 * np.log10(arr[ok])).astype(np.float32)
    return out


def to_linear(arr: np.ndarray, valid_mask: np.ndarray) -> np.ndarray:
    out = np.full_like(arr, np.nan, dtype=np.float32)
    ok = valid_mask & np.isfinite(arr)
    out[ok] = np.power(10.0, arr[ok] / 10.0).astype(np.float32)
    return out


def convert_radiometric_domain(
    arr: np.ndarray,
    valid_mask: np.ndarray,
    src_unit: str,
    dst_unit: str,
) -> np.ndarray:
    if src_unit == dst_unit:
        return np.where(valid_mask & np.isfinite(arr), arr, np.nan).astype(np.float32)
    if src_unit == "linear_power" and dst_unit == "db":
        return to_db(arr, valid_mask)
    if src_unit == "db" and dst_unit == "linear_power":
        return to_linear(arr, valid_mask)
    raise ValueError(f"Unsupported radiometric unit conversion: {src_unit} -> {dst_unit}")


def lee_speckle_filter(img: np.ndarray, valid_mask: np.ndarray, size: int = 3) -> np.ndarray:
    """Simple Lee-style local MMSE speckle filter in linear power domain."""
    work = np.where(valid_mask & np.isfinite(img), img, 0.0).astype(np.float64)
    wt = valid_mask.astype(np.float64)
    sum_wt = np.maximum(ndimage.uniform_filter(wt, size=size, mode="nearest") * (size * size), 1.0)
    local_mean = (ndimage.uniform_filter(work, size=size, mode="nearest") * (size * size)) / sum_wt
    local_sq = (ndimage.uniform_filter(work ** 2, size=size, mode="nearest") * (size * size)) / sum_wt
    local_var = np.maximum(local_sq - local_mean ** 2, 0.0)
    noise_var = float(np.nanmedian(local_var[valid_mask])) if np.any(valid_mask) else 0.0
    k = np.where(local_var > 1e-12, np.maximum(0.0, (local_var - noise_var) / (local_var + 1e-12)), 0.0)
    filtered = local_mean + k * (work - local_mean)
    return np.where(valid_mask, filtered, np.nan).astype(np.float32)


def compute_local_incidence_angle_and_masks(
    dem: np.ndarray,
    valid_dem_mask: np.ndarray,
    cell_size_m: float,
    nominal_incidence_deg: Optional[np.ndarray] = None,
    azimuth_deg: Optional[float] = None,
    has_orbital_state_vectors: bool = False,
    layover_lia_min_deg: float = 5.0,
    shadow_lia_max_deg: float = 85.0,
) -> Dict[str, Any]:
    """
    Compute Local Incidence Angle (LIA) from DEM surface normals and radar look vector.
    Explicitly marks methodology as approximate_or_unavailable when orbital state vectors
    or viewing geometry are missing.
    """
    valid_bool = valid_dem_mask.astype(bool)
    if nominal_incidence_deg is None or azimuth_deg is None:
        return {
            "local_incidence_angle": np.full(dem.shape, np.nan, dtype=np.float32),
            "layover_mask": np.zeros(dem.shape, dtype=np.uint8),
            "shadow_mask": np.zeros(dem.shape, dtype=np.uint8),
            "geometry_valid_mask": valid_bool.astype(np.uint8),
            "lia_methodology": "unavailable_missing_viewing_geometry",
        }

    dem_work = dem.astype(np.float64)
    if not np.all(valid_bool):
        _, idx = ndimage.distance_transform_edt(~valid_bool, return_indices=True)
        dem_work = dem_work[idx[0], idx[1]]

    dz_dy, dz_dx = np.gradient(dem_work, cell_size_m, cell_size_m)
    # Surface normal n = (-dz/dx, -dz/dy, 1) / ||...||
    norm = np.sqrt(dz_dx ** 2 + dz_dy ** 2 + 1.0)
    nx = -dz_dx / norm
    ny = -dz_dy / norm
    nz = 1.0 / norm

    theta = np.radians(nominal_incidence_deg.astype(np.float64))
    phi = math.radians(azimuth_deg)
    # Unit vector from ground toward sensor
    lx = np.sin(theta) * math.sin(phi)
    ly = np.sin(theta) * math.cos(phi)
    lz = np.cos(theta)

    cos_lia = np.clip(nx * lx + ny * ly + nz * lz, -1.0, 1.0)
    lia_deg = np.degrees(np.arccos(cos_lia)).astype(np.float32)

    layover = valid_bool & (lia_deg < layover_lia_min_deg)
    shadow = valid_bool & (lia_deg > shadow_lia_max_deg)
    geom_valid = valid_bool & (~layover) & (~shadow) & np.isfinite(lia_deg)

    methodology = "dem_normal_orbital_look_vector" if has_orbital_state_vectors else "approximate_nominal_incidence_without_state_vectors"
    return {
        "local_incidence_angle": np.where(valid_bool, lia_deg, np.nan).astype(np.float32),
        "layover_mask": layover.astype(np.uint8),
        "shadow_mask": shadow.astype(np.uint8),
        "geometry_valid_mask": geom_valid.astype(np.uint8),
        "lia_methodology": methodology,
    }


def compute_forest_reference_stats(
    vh_arr: np.ndarray,
    sar_valid_mask: np.ndarray,
    forest_reference_mask: np.ndarray,
    exclusion_mask: Optional[np.ndarray] = None,
    config: Optional[SARDisturbanceConfig] = None,
) -> Dict[str, np.ndarray]:
    """
    Compute 1 km neighborhood robust forest reference statistics (mu_forest_1km, sigma_forest_1km)
    excluding roads, built-up, water, scars, layover/shadow, and invalid SAR pixels.
    """
    cfg = config or SARDisturbanceConfig()
    valid_bool = sar_valid_mask.astype(bool) & np.isfinite(vh_arr)
    ref_mask = valid_bool & forest_reference_mask.astype(bool)
    if exclusion_mask is not None:
        ref_mask &= ~exclusion_mask.astype(bool)

    radius_px = max(1, int(round(cfg.forest_ring_radius_m / max(cfg.pixel_size_m, 1.0))))
    size_px = 2 * radius_px + 1

    # Count valid forest reference pixels in local neighborhood
    ref_count = np.round(
        ndimage.uniform_filter(ref_mask.astype(np.float64), size=size_px, mode="constant", cval=0.0)
        * (size_px * size_px)
    ).astype(np.int32)

    ref_vals = np.where(ref_mask, vh_arr.astype(np.float64), 0.0)
    sum_vals = ndimage.uniform_filter(ref_vals, size=size_px, mode="constant", cval=0.0) * (size_px * size_px)
    sum_sq = ndimage.uniform_filter(ref_vals ** 2, size=size_px, mode="constant", cval=0.0) * (size_px * size_px)

    enough = ref_count >= cfg.min_reference_pixels
    safe_count = np.maximum(ref_count, 1)
    mu = np.where(enough, sum_vals / safe_count, np.nan)
    var = np.where(enough, np.maximum((sum_sq / safe_count) - (mu ** 2), 0.0), np.nan)
    sigma = np.sqrt(var)

    min_sigma = cfg.min_sigma_db if cfg.statistical_domain == "db" else cfg.min_sigma_linear
    sigma = np.where(enough, np.maximum(sigma, min_sigma), np.nan)

    return {
        "mu_forest_1km": mu.astype(np.float32),
        "sigma_forest_1km": sigma.astype(np.float32),
        "valid_reference_pixel_count": ref_count,
    }


def compute_vh_disturbance(
    acquisitions: Sequence[SARAcquisition],
    dem: Optional[np.ndarray] = None,
    valid_dem_mask: Optional[np.ndarray] = None,
    forest_reference_mask: Optional[np.ndarray] = None,
    exclusion_mask: Optional[np.ndarray] = None,
    road_proximity_mask: Optional[np.ndarray] = None,
    config: Optional[SARDisturbanceConfig] = None,
) -> Dict[str, Any]:
    """
    Compute acquisition-aware, orbit-consistent Z_VH(x, t) and two-pass confirmed
    potential SAR disturbance indicators.
    """
    cfg = config or SARDisturbanceConfig()
    if not acquisitions:
        return {
            "status": "BLOCKED_MISSING_SAR",
            "missing_inputs": ["sentinel1_grd_acquisitions"],
            "note": "No Sentinel-1 acquisitions provided; no synthetic SAR disturbance generated.",
        }

    shape = acquisitions[0].vh.shape
    if valid_dem_mask is None:
        valid_dem_mask = np.ones(shape, dtype=np.uint8)
    if forest_reference_mask is None:
        forest_reference_mask = np.ones(shape, dtype=bool)

    # Group by compatible orbit geometry (orbit_direction, relative_orbit)
    orbit_groups: Dict[Tuple[str, int], List[SARAcquisition]] = {}
    for acq in acquisitions:
        key = (acq.orbit_direction.upper(), int(acq.relative_orbit))
        orbit_groups.setdefault(key, []).append(acq)

    per_acq_z: List[Dict[str, Any]] = []
    confirmed_any = np.zeros(shape, dtype=bool)
    obs_count = np.zeros(shape, dtype=np.int32)
    latest_z_vh = np.full(shape, np.nan, dtype=np.float32)
    latest_valid = np.zeros(shape, dtype=bool)
    lia_methodologies: List[str] = []

    for orbit_key, group in orbit_groups.items():
        group_sorted = sorted(group, key=lambda a: a.timestamp)
        prev_candidate = np.zeros(shape, dtype=bool)
        prev_valid = np.zeros(shape, dtype=bool)

        for idx, acq in enumerate(group_sorted):
            raw_valid = (
                acq.valid_mask.astype(bool)
                if acq.valid_mask is not None
                else np.isfinite(acq.vh)
            )
            if acq.unit == "linear_power":
                raw_valid &= acq.vh > 0.0

            # Speckle filter in linear power before converting to statistical domain
            vh_lin = convert_radiometric_domain(acq.vh, raw_valid, acq.unit, "linear_power")
            vh_filt_lin = lee_speckle_filter(vh_lin, raw_valid, size=cfg.speckle_filter_size)
            vh_stat = convert_radiometric_domain(vh_filt_lin, raw_valid, "linear_power", cfg.statistical_domain)

            # LIA & layover/shadow masking
            if dem is not None:
                lia_res = compute_local_incidence_angle_and_masks(
                    dem=dem,
                    valid_dem_mask=valid_dem_mask,
                    cell_size_m=cfg.pixel_size_m,
                    nominal_incidence_deg=acq.nominal_incidence_deg,
                    azimuth_deg=acq.azimuth_deg,
                    has_orbital_state_vectors=acq.has_orbital_state_vectors,
                    layover_lia_min_deg=cfg.layover_lia_min_deg,
                    shadow_lia_max_deg=cfg.shadow_lia_max_deg,
                )
                geom_valid = lia_res["geometry_valid_mask"].astype(bool)
                lia_methodologies.append(lia_res["lia_methodology"])
            else:
                geom_valid = raw_valid
                lia_methodologies.append("unavailable_missing_dem")

            sar_valid = raw_valid & geom_valid & np.isfinite(vh_stat)

            # Acquisition-aware rolling median reference over compatible orbit
            win_start = acq.timestamp - timedelta(days=cfg.rolling_window_days)
            ref_stack = []
            for prev_item in per_acq_z:
                if prev_item["orbit_key"] == orbit_key and win_start <= prev_item["timestamp"] <= acq.timestamp:
                    ref_stack.append(prev_item["vh_stat"])
            ref_stack.append(vh_stat)
            vh_rolling = np.nanmedian(np.stack(ref_stack, axis=0), axis=0).astype(np.float32)

            forest_stats = compute_forest_reference_stats(
                vh_arr=vh_rolling,
                sar_valid_mask=sar_valid,
                forest_reference_mask=forest_reference_mask,
                exclusion_mask=exclusion_mask,
                config=cfg,
            )
            mu = forest_stats["mu_forest_1km"]
            sigma = forest_stats["sigma_forest_1km"]
            ref_ok = np.isfinite(mu) & np.isfinite(sigma) & (sigma > 0.0)

            z_vh = np.where(sar_valid & ref_ok, (vh_stat - mu) / sigma, np.nan).astype(np.float32)
            cand = sar_valid & ref_ok & (z_vh < cfg.z_vh_threshold)

            # Two-pass persistence within compatible orbit geometry
            two_pass = cand & prev_candidate & prev_valid
            confirmed_any |= two_pass
            obs_count += sar_valid.astype(np.int32)
            latest_z_vh = np.where(sar_valid & np.isfinite(z_vh), z_vh, latest_z_vh)
            latest_valid |= sar_valid

            prev_candidate = cand
            prev_valid = sar_valid
            per_acq_z.append(
                {
                    "acquisition_id": acq.acquisition_id,
                    "timestamp": acq.timestamp,
                    "orbit_key": orbit_key,
                    "vh_stat": vh_stat,
                    "z_vh": z_vh,
                    "candidate_count": int(cand.sum()),
                    "two_pass_confirmed_count": int(two_pass.sum()),
                }
            )

    # Confidence increases with persistence + magnitude + road-cut proximity
    confidence = np.zeros(shape, dtype=np.float32)
    z_mag = np.clip((-latest_z_vh - abs(cfg.z_vh_threshold)) / 2.5, 0.0, 1.0)
    z_mag = np.where(np.isfinite(z_mag), z_mag, 0.0)
    confidence = np.where(confirmed_any, 0.6 + 0.3 * z_mag, 0.0)
    if road_proximity_mask is not None:
        confidence = np.where(confirmed_any & road_proximity_mask.astype(bool), np.minimum(1.0, confidence + 0.1), confidence)

    return {
        "status": "COMPLETED",
        "indicator_semantics": "potential_sar_disturbance",
        "statistical_domain": cfg.statistical_domain,
        "lia_methodologies": sorted(set(lia_methodologies)),
        "z_vh": latest_z_vh.astype(np.float32),
        "sar_disturbance_mask": confirmed_any.astype(np.uint8),
        "sar_disturbance_confidence": confidence.astype(np.float32),
        "sar_observation_count": obs_count.astype(np.int32),
        "sar_valid_mask": latest_valid.astype(np.uint8),
        "scenes_processed": len(acquisitions),
        "orbit_groups": [f"{k[0]}_R{k[1]}" for k in sorted(orbit_groups.keys())],
        "candidate_pixels_total": sum(x["candidate_count"] for x in per_acq_z),
        "two_pass_confirmed_pixels": int(confirmed_any.sum()),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Stage 3: Sentinel-1 SAR Potential Disturbance Engine")
    parser.add_argument("--config", type=str, default=None, help="Optional JSON config path")
    parser.add_argument("--input", type=str, default=None, help="Directory of Sentinel-1 GRD scenes")
    parser.add_argument("--output", type=str, default="checkpoints/sar_disturbance", help="Output directory")
    parser.add_argument("--corridor", type=str, nargs="+", default=["NH-37", "NH-2"], help="Corridor filter")
    parser.add_argument("--dry-run", action="store_true", help="Check input availability without processing")
    parser.add_argument("--force-recompute", action="store_true", help="Force recomputation")
    parser.add_argument("--verbose", action="store_true", help="Verbose logging")
    args = parser.parse_args()

    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO)
    if args.input is None or not Path(args.input).exists() or not any(Path(args.input).glob("*.tif*")):
        report = {
            "status": "DRY_RUN_MISSING_SAR" if args.dry_run else "BLOCKED_MISSING_SAR",
            "missing_inputs": ["sentinel1_grd_geotiff_scenes"],
            "note": "No calibrated Sentinel-1 GRD scenes found. Pipeline did not fabricate SAR observations.",
        }
        print(json.dumps(report, indent=2))
        return

    print(json.dumps({"status": "READY", "input_dir": args.input}, indent=2))


if __name__ == "__main__":
    main()
