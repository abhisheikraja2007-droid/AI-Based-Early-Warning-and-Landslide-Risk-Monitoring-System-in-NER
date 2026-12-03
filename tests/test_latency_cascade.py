from datetime import datetime, timedelta, timezone
import numpy as np

from ml.temporal_engine.weather_qc import (
    WeatherQCConfig,
    normalize_rainfall_observation,
    select_latency_aware_weather_source,
)


def _sat_obs(sid: str, val: float, age_min: float):
    t_now = datetime(2025, 7, 15, 12, 0, tzinfo=timezone.utc)
    ts = t_now - timedelta(minutes=age_min)
    return normalize_rainfall_observation(
        source_id=sid,
        source_name=sid,
        station_or_cell_id="CELL1",
        timestamp=ts,
        interval_start=ts - timedelta(minutes=30),
        interval_end=ts,
        raw_value=val,
        unit="mm",
        lat=24.75,
        lon=93.65,
        source_resolution="0.1deg",
        source_provenance="test",
        now_utc=t_now,
    )


def test_latency_cascade_fresh_stale_and_unavailable():
    cfg = WeatherQCConfig(satellite_freshness_minutes=240.0, imd_freshness_minutes=1440.0)

    # 1. Fresh IMERG selected
    r1 = select_latency_aware_weather_source(imerg_obs=_sat_obs("IMERG", 12.5, 60.0), config=cfg)
    assert r1["overall_status"] == "WEATHER_VALID"
    assert r1["selected_source"] == "GPM_IMERG_EARLY"
    assert r1["source_age_minutes"] == 60.0

    # 2. Stale IMERG falls back to fresh GSMaP
    r2 = select_latency_aware_weather_source(
        imerg_obs=_sat_obs("IMERG", 12.5, 300.0),
        gsmap_obs=_sat_obs("GSMAP", 9.0, 90.0),
        config=cfg,
    )
    assert r2["overall_status"] == "WEATHER_DEGRADED"
    assert r2["selected_source"] == "GSMAP_NOW"
    assert r2["fallback_history"][0]["status"] == "DATA_STALE"

    # 3. All sources stale -> WEATHER_STALE and NaN (NO zero substitution)
    r3 = select_latency_aware_weather_source(
        imerg_obs=_sat_obs("IMERG", 5.0, 300.0),
        imd_obs=_sat_obs("IMD", 4.0, 2000.0),
        config=cfg,
    )
    assert r3["overall_status"] == "WEATHER_STALE"
    assert np.isnan(r3["rainfall_mm"])

    # 4. All sources unavailable -> WEATHER_UNAVAILABLE and NaN
    r4 = select_latency_aware_weather_source(config=cfg)
    assert r4["overall_status"] == "WEATHER_UNAVAILABLE"
    assert np.isnan(r4["rainfall_mm"])
