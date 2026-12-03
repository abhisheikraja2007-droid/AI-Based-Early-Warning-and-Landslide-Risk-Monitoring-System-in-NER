import numpy as np

from ml.temporal_engine.smap_soil_moisture import SMAPMissingSafeProcessor


def test_smap_missing_safe_and_quality_flags():
    # Missing array -> BLOCKED_MISSING_SMAP, NaN
    miss = SMAPMissingSafeProcessor.process_smap_array(None)
    assert miss["status"] == "BLOCKED_MISSING_SMAP"
    assert miss["smap_available"] is False
    assert np.isnan(miss["smap_surface_sm"])

    # Valid dry-soil (0.02), nodata (-9999), and bad quality flag (bit 0 == 1)
    sm = np.array([[0.02, -9999.0], [0.35, 0.25]], dtype=np.float32)
    qf = np.array([[0, 0], [1, 0]], dtype=np.int32)
    res = SMAPMissingSafeProcessor.process_smap_array(
        sm,
        quality_flag=qf,
        acquisition_timestamp_utc="2025-07-15T06:00:00+00:00",
        reference_timestamp_utc="2025-07-15T12:00:00+00:00",
    )
    grid = res["soil_moisture_grid"]
    assert res["smap_available"] is True
    assert np.isclose(grid[0, 0], 0.02)  # Dry soil preserved
    assert np.isnan(grid[0, 1])          # Nodata -> NaN
    assert np.isnan(grid[1, 0])          # Bad quality flag -> NaN
    assert res["smap_valid_fraction"] == 0.5
    assert res["smap_data_age_minutes"] == 360.0
