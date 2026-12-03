from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

logger = logging.getLogger(__name__)

SUPPORTED_RAINFALL_UNITS = {"mm", "millimeter", "millimeters", "millimetre", "millimetres", "kg m-2", "kg/m2"}


@dataclass
class WeatherQCConfig:
    stuck_zero_sat_threshold_mm: float = 10.0
    stuck_zero_neighbour_threshold_mm: float = 8.0
    min_valid_neighbours: int = 3
    max_hourly_rainfall_mm: float = 150.0
    max_telemetry_age_minutes: float = 90.0
    spatial_residual_sigma: float = 3.5
    min_stations_for_residual_qc: int = 4
    min_mad_floor_mm: float = 1.0
    satellite_freshness_minutes: float = 240.0
    imd_freshness_minutes: float = 1440.0
    spatial_colocation_tol_deg: float = 0.25


@dataclass
class NormalizedRainfallObs:
    source_id: str
    source_name: str
    station_or_cell_id: str
    timestamp: datetime
    interval_start: datetime
    interval_end: datetime
    rainfall_mm: float
    spatial_coordinates: Tuple[float, float]  # (lat, lon)
    source_resolution: str
    source_provenance: str
    data_age_minutes: float = 0.0
    qc_status: str = "VALID"
    qc_reasons: List[str] = field(default_factory=list)
    raw_value: Optional[float] = None
    raw_unit: str = "mm"
    residual_mm: Optional[float] = None


def ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def convert_to_mm(value: float, unit: str) -> float:
    u = unit.strip().lower()
    if u in SUPPORTED_RAINFALL_UNITS:
        return float(value)
    if u in {"m", "meter", "metre"}:
        return float(value) * 1000.0
    if u in {"cm", "centimeter", "centimetre"}:
        return float(value) * 10.0
    raise ValueError(f"Unsupported or ambiguous rainfall unit: '{unit}'")


def normalize_rainfall_observation(
    source_id: str,
    source_name: str,
    station_or_cell_id: str,
    timestamp: datetime,
    interval_start: datetime,
    interval_end: datetime,
    raw_value: Optional[float],
    unit: str,
    lat: float,
    lon: float,
    source_resolution: str,
    source_provenance: str,
    now_utc: Optional[datetime] = None,
) -> NormalizedRainfallObs:
    t_now = ensure_utc(now_utc or datetime.now(timezone.utc))
    ts = ensure_utc(timestamp)
    i_start = ensure_utc(interval_start)
    i_end = ensure_utc(interval_end)
    age_min = (t_now - ts).total_seconds() / 60.0

    reasons: List[str] = []
    status = "VALID"
    if raw_value is None or not np.isfinite(raw_value):
        rain_mm = float("nan")
        status = "MISSING_OBSERVATION"
        reasons.append("MISSING_OBSERVATION: raw_value is null or non-finite")
    else:
        rain_mm = convert_to_mm(float(raw_value), unit)

    return NormalizedRainfallObs(
        source_id=source_id,
        source_name=source_name,
        station_or_cell_id=station_or_cell_id,
        timestamp=ts,
        interval_start=i_start,
        interval_end=i_end,
        rainfall_mm=rain_mm,
        data_age_minutes=age_min,
        spatial_coordinates=(float(lat), float(lon)),
        source_resolution=source_resolution,
        source_provenance=source_provenance,
        qc_status=status,
        qc_reasons=reasons,
        raw_value=raw_value,
        raw_unit=unit,
    )


def _add_qc_failure(obs: NormalizedRainfallObs, status: str, reason: str) -> None:
    obs.qc_reasons.append(reason)
    if obs.qc_status == "VALID":
        obs.qc_status = status
    elif status not in obs.qc_status:
        # Preserve primary failure while keeping all reasons in qc_reasons
        obs.qc_status = f"{obs.qc_status}|{status}"


def apply_physical_range_and_freshness_qc(
    obs: NormalizedRainfallObs,
    config: Optional[WeatherQCConfig] = None,
) -> NormalizedRainfallObs:
    """Rule 2: Configurable physical range (scaled by accumulation duration) & telemetry heartbeat."""
    cfg = config or WeatherQCConfig()
    if np.isnan(obs.rainfall_mm):
        return obs

    duration_hours = max((obs.interval_end - obs.interval_start).total_seconds() / 3600.0, 1e-3)
    # Scale hourly max threshold to the observation's actual accumulation window
    max_allowed_mm = cfg.max_hourly_rainfall_mm * duration_hours

    if obs.rainfall_mm < 0.0 or obs.rainfall_mm > max_allowed_mm:
        _add_qc_failure(
            obs,
            "PHYSICAL_RANGE_FAILURE",
            f"PHYSICAL_RANGE_FAILURE: {obs.rainfall_mm:.2f} mm outside [0, {max_allowed_mm:.2f}] mm for {duration_hours:.2f}h window",
        )

    if obs.data_age_minutes > cfg.max_telemetry_age_minutes:
        _add_qc_failure(
            obs,
            "TELEMETRY_STALE",
            f"TELEMETRY_STALE: age {obs.data_age_minutes:.1f} min > {cfg.max_telemetry_age_minutes:.1f} min",
        )
    return obs


def apply_stuck_zero_qc(
    aws_obs: NormalizedRainfallObs,
    colocated_satellite_obs: Optional[Sequence[NormalizedRainfallObs]] = None,
    neighbour_obs: Optional[Sequence[NormalizedRainfallObs]] = None,
    config: Optional[WeatherQCConfig] = None,
) -> NormalizedRainfallObs:
    """
    Rule 1: Stuck-zero / clogged-funnel detection over matching temporal windows.
    Requires matching interval_start/interval_end (within 5 min tolerance) and sufficient neighbours.
    """
    cfg = config or WeatherQCConfig()
    if np.isnan(aws_obs.rainfall_mm) or aws_obs.rainfall_mm != 0.0:
        return aws_obs

    def _same_window(other: NormalizedRainfallObs) -> bool:
        dt_start = abs((other.interval_start - aws_obs.interval_start).total_seconds())
        dt_end = abs((other.interval_end - aws_obs.interval_end).total_seconds())
        return dt_start <= 300.0 and dt_end <= 300.0

    # Check co-located satellite over matching window
    if colocated_satellite_obs:
        matching_sat = [
            s for s in colocated_satellite_obs
            if _same_window(s)
            and np.isfinite(s.rainfall_mm)
            and abs(s.spatial_coordinates[0] - aws_obs.spatial_coordinates[0]) <= cfg.spatial_colocation_tol_deg
            and abs(s.spatial_coordinates[1] - aws_obs.spatial_coordinates[1]) <= cfg.spatial_colocation_tol_deg
        ]
        if matching_sat:
            sat_max = max(s.rainfall_mm for s in matching_sat)
            if sat_max > cfg.stuck_zero_sat_threshold_mm:
                _add_qc_failure(
                    aws_obs,
                    "STUCK_ZERO_SUSPECTED",
                    f"STUCK_ZERO_SUSPECTED: AWS=0.0 mm while co-located satellite={sat_max:.2f} mm > {cfg.stuck_zero_sat_threshold_mm:.1f} mm",
                )

    # Check valid neighbouring grid/station median
    if neighbour_obs:
        matching_nbr = [
            n for n in neighbour_obs
            if n.station_or_cell_id != aws_obs.station_or_cell_id
            and _same_window(n)
            and np.isfinite(n.rainfall_mm)
            and n.qc_status == "VALID"
        ]
        if len(matching_nbr) >= cfg.min_valid_neighbours:
            nbr_med = float(np.median([n.rainfall_mm for n in matching_nbr]))
            if nbr_med > cfg.stuck_zero_neighbour_threshold_mm:
                _add_qc_failure(
                    aws_obs,
                    "STUCK_ZERO_SUSPECTED",
                    f"STUCK_ZERO_SUSPECTED: AWS=0.0 mm while {len(matching_nbr)}-neighbour median={nbr_med:.2f} mm > {cfg.stuck_zero_neighbour_threshold_mm:.1f} mm",
                )

    return aws_obs


def apply_spatial_residual_qc(
    station_obs_list: Sequence[NormalizedRainfallObs],
    matched_grid_values_mm: Sequence[float],
    config: Optional[WeatherQCConfig] = None,
) -> List[NormalizedRainfallObs]:
    """
    Rule 3: Leave-one-out robust MAD spatial residual outlier detection:
      r_i = R_AWS,i - R_grid,i
    """
    cfg = config or WeatherQCConfig()
    if len(station_obs_list) != len(matched_grid_values_mm):
        raise ValueError("station_obs_list and matched_grid_values_mm must have equal length.")

    valid_indices = [
        i for i, (obs, gval) in enumerate(zip(station_obs_list, matched_grid_values_mm))
        if np.isfinite(obs.rainfall_mm) and np.isfinite(gval) and "PHYSICAL_RANGE_FAILURE" not in obs.qc_status
    ]
    residuals = {i: float(station_obs_list[i].rainfall_mm - matched_grid_values_mm[i]) for i in valid_indices}

    for i, obs in enumerate(station_obs_list):
        if i not in residuals:
            continue
        obs.residual_mm = residuals[i]
        # Leave-one-out reference pool
        other_res = np.array([residuals[j] for j in valid_indices if j != i], dtype=np.float64)
        if other_res.size < (cfg.min_stations_for_residual_qc - 1):
            obs.qc_reasons.append(
                f"QC_INSUFFICIENT_REFERENCE_DATA: only {other_res.size} peer stations available (< {cfg.min_stations_for_residual_qc - 1})"
            )
            if obs.qc_status == "VALID":
                obs.qc_status = "QC_INSUFFICIENT_REFERENCE_DATA"
            continue

        med = float(np.median(other_res))
        mad = float(np.median(np.abs(other_res - med)))
        sigma_eq = max(1.4826 * mad, cfg.min_mad_floor_mm)
        z_res = abs(residuals[i] - med) / sigma_eq
        if z_res > cfg.spatial_residual_sigma:
            _add_qc_failure(
                obs,
                "SPATIAL_RESIDUAL_OUTLIER",
                f"SPATIAL_RESIDUAL_OUTLIER: residual={residuals[i]:.2f} mm, loo_med={med:.2f} mm, sigma_eq={sigma_eq:.2f} mm, z={z_res:.2f} > {cfg.spatial_residual_sigma}",
            )

    return list(station_obs_list)


def select_latency_aware_weather_source(
    imerg_obs: Optional[NormalizedRainfallObs] = None,
    gsmap_obs: Optional[NormalizedRainfallObs] = None,
    imd_obs: Optional[NormalizedRainfallObs] = None,
    imerg_path: Optional[str | Path] = None,
    gsmap_path: Optional[str | Path] = None,
    imd_path: Optional[str | Path] = None,
    config: Optional[WeatherQCConfig] = None,
) -> Dict[str, Any]:
    """
    Latency-aware weather source cascade:
      1. GPM IMERG Early
      2. GSMaP NOW
      3. IMD 0.25-deg NetCDF
    Distinguishes unavailable, unreadable, stale (DATA_STALE), QC-invalid, and fresh QC-valid.
    Never substitutes zero rainfall when all sources are unavailable or stale.
    """
    cfg = config or WeatherQCConfig()
    candidates = [
        ("GPM_IMERG_EARLY", imerg_obs, imerg_path, cfg.satellite_freshness_minutes),
        ("GSMAP_NOW", gsmap_obs, gsmap_path, cfg.satellite_freshness_minutes),
        ("IMD_025_NETCDF", imd_obs, imd_path, cfg.imd_freshness_minutes),
    ]

    fallback_history: List[Dict[str, Any]] = []
    selected: Optional[NormalizedRainfallObs] = None
    selected_name: Optional[str] = None
    stale_candidates: List[Dict[str, Any]] = []

    for name, obs, path, max_age_min in candidates:
        if obs is None:
            reason = "SOURCE_UNAVAILABLE"
            if path is not None and Path(path).exists():
                reason = "SOURCE_PRESENT_NOT_LOADED_OR_UNREADABLE"
            fallback_history.append({"source": name, "status": "MISSING_SOURCE", "reason": reason})
            continue

        if np.isnan(obs.rainfall_mm):
            fallback_history.append({"source": name, "status": "MISSING_OBSERVATION", "reason": "NaN rainfall"})
            continue

        if obs.data_age_minutes > max_age_min:
            _add_qc_failure(
                obs,
                "DATA_STALE",
                f"DATA_STALE: age {obs.data_age_minutes:.1f} min > {max_age_min:.1f} min",
            )
            entry = {
                "source": name,
                "status": "DATA_STALE",
                "data_age_minutes": round(obs.data_age_minutes, 2),
                "reason": f"Exceeded {max_age_min} min freshness threshold",
            }
            fallback_history.append(entry)
            stale_candidates.append(entry)
            continue

        if "PHYSICAL_RANGE_FAILURE" in obs.qc_status or "STUCK_ZERO_SUSPECTED" in obs.qc_status:
            fallback_history.append(
                {
                    "source": name,
                    "status": obs.qc_status,
                    "data_age_minutes": round(obs.data_age_minutes, 2),
                    "reason": "; ".join(obs.qc_reasons),
                }
            )
            continue

        selected = obs
        selected_name = name
        fallback_history.append(
            {
                "source": name,
                "status": "SELECTED_VALID",
                "data_age_minutes": round(obs.data_age_minutes, 2),
                "qc_status": obs.qc_status,
            }
        )
        break

    if selected is not None:
        overall_status = "WEATHER_VALID" if selected_name == "GPM_IMERG_EARLY" else "WEATHER_DEGRADED"
        return {
            "overall_status": overall_status,
            "selected_source": selected_name,
            "selected_observation": selected,
            "rainfall_mm": float(selected.rainfall_mm),
            "source_age_minutes": round(selected.data_age_minutes, 2),
            "qc_status": selected.qc_status,
            "fallback_history": fallback_history,
        }

    overall = "WEATHER_STALE" if stale_candidates else "WEATHER_UNAVAILABLE"
    return {
        "overall_status": overall,
        "selected_source": None,
        "selected_observation": None,
        "rainfall_mm": float("nan"),
        "source_age_minutes": None,
        "qc_status": "DATA_STALE" if stale_candidates else "MISSING_SOURCE",
        "fallback_history": fallback_history,
    }
