from datetime import datetime, timedelta, timezone
import numpy as np
import pytest

from ml.temporal_engine.weather_qc import (
    WeatherQCConfig,
    apply_physical_range_and_freshness_qc,
    apply_spatial_residual_qc,
    apply_stuck_zero_qc,
    normalize_rainfall_observation,
)


def _obs(sid: str, val: float, hours: float = 3.0, age_min: float = 15.0, unit: str = "mm", lat: float = 24.75, lon: float = 93.65):
    t_now = datetime(2025, 7, 15, 12, 0, tzinfo=timezone.utc)
    ts = t_now - timedelta(minutes=age_min)
    return normalize_rainfall_observation(
        source_id="AWS",
        source_name="Test AWS",
        station_or_cell_id=sid,
        timestamp=ts,
        interval_start=ts - timedelta(hours=hours),
        interval_end=ts,
        raw_value=val,
        unit=unit,
        lat=lat,
        lon=lon,
        source_resolution="point",
        source_provenance="unit_test",
        now_utc=t_now,
    )


def test_unsupported_unit_rejected():
    with pytest.raises(ValueError, match="Unsupported or ambiguous rainfall unit"):
        _obs("S1", 5.0, unit="inches_ambiguous")


def test_stuck_zero_satellite_and_neighbour_and_valid_zero():
    cfg = WeatherQCConfig(stuck_zero_sat_threshold_mm=10.0, stuck_zero_neighbour_threshold_mm=8.0, min_valid_neighbours=3)
    aws_zero = _obs("S1", 0.0, hours=3.0)
    sat_high = _obs("SAT", 14.0, hours=3.0)
    apply_stuck_zero_qc(aws_zero, colocated_satellite_obs=[sat_high], config=cfg)
    assert "STUCK_ZERO_SUSPECTED" in aws_zero.qc_status

    # Temporal-window mismatch (1h sat vs 3h aws) must NOT trigger stuck-zero
    aws_valid_zero = _obs("S2", 0.0, hours=3.0)
    sat_mismatch = _obs("SAT_1H", 20.0, hours=1.0)
    apply_stuck_zero_qc(aws_valid_zero, colocated_satellite_obs=[sat_mismatch], config=cfg)
    assert aws_valid_zero.qc_status == "VALID"

    # Neighbour median > 8 mm triggers stuck-zero
    aws_nbr_zero = _obs("S3", 0.0, hours=3.0)
    nbrs = [_obs("N1", 10.0), _obs("N2", 12.0), _obs("N3", 9.0)]
    apply_stuck_zero_qc(aws_nbr_zero, neighbour_obs=nbrs, config=cfg)
    assert "STUCK_ZERO_SUSPECTED" in aws_nbr_zero.qc_status


def test_physical_range_stale_and_simultaneous_failures():
    cfg = WeatherQCConfig(max_hourly_rainfall_mm=150.0, max_telemetry_age_minutes=90.0)
    bad = _obs("S1", 200.0, hours=1.0, age_min=120.0)
    apply_physical_range_and_freshness_qc(bad, cfg)
    assert "PHYSICAL_RANGE_FAILURE" in bad.qc_status
    assert "TELEMETRY_STALE" in bad.qc_status
    assert len(bad.qc_reasons) == 2

    # Freshness boundary: exactly 90.0 min is valid; 90.1 min is stale
    b90 = _obs("S2", 10.0, hours=1.0, age_min=90.0)
    apply_physical_range_and_freshness_qc(b90, cfg)
    assert b90.qc_status == "VALID"


def test_spatial_residual_outlier_and_sparse_coverage():
    cfg = WeatherQCConfig(spatial_residual_sigma=3.5, min_stations_for_residual_qc=4)
    # Sparse (<4 stations) -> QC_INSUFFICIENT_REFERENCE_DATA
    sparse = [_obs("A", 50.0), _obs("B", 10.0)]
    apply_spatial_residual_qc(sparse, [10.0, 10.0], cfg)
    assert sparse[0].qc_status == "QC_INSUFFICIENT_REFERENCE_DATA"

    # 5 stations: 4 match grid (~0 residual), 1 has +40 mm residual -> outlier
    stations = [_obs(f"S{i}", 10.0) for i in range(4)] + [_obs("OUT", 50.0)]
    apply_spatial_residual_qc(stations, [10.0] * 5, cfg)
    assert stations[4].qc_status == "SPATIAL_RESIDUAL_OUTLIER"
    assert stations[0].qc_status == "VALID"
