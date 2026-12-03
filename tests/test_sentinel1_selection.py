import numpy as np

from ml.spatial_unet.fetch_ner_rasters import aggregate_s1_linear_power, select_comparable_s1_passes


def test_s1_orbit_grouping_and_two_pass_selection():
    acqs = [
        {"product_id": "D1", "timestamp": "2025-11-02T00:00:00", "orbit_direction": "DESCENDING", "relative_orbit": 41},
        {"product_id": "D2", "timestamp": "2025-11-14T00:00:00", "orbit_direction": "DESCENDING", "relative_orbit": 41},
        {"product_id": "D3", "timestamp": "2026-01-10T00:00:00", "orbit_direction": "DESCENDING", "relative_orbit": 41},
        {"product_id": "A1", "timestamp": "2025-11-15T00:00:00", "orbit_direction": "ASCENDING", "relative_orbit": 114},
    ]
    sel = select_comparable_s1_passes(acqs, min_sep_days=6, max_sep_days=24)
    assert len(sel["comparable_pairs"]) == 1
    assert sel["comparable_pairs"][0]["prev_id"] == "D1"
    assert sel["comparable_pairs"][0]["curr_id"] == "D2"
    assert len(sel["temporal_gaps"]) == 1  # 57-day gap D2->D3 flagged


def test_s1_linear_power_aggregation_not_arithmetic_db():
    # -10 dB (0.1) and -20 dB (0.01) -> median linear = 0.055 -> ~ -12.596 dB (NOT -15 dB)
    stack = np.array([[[-10.0]], [[-20.0]]], dtype=np.float32)
    agg = aggregate_s1_linear_power(stack)
    assert np.isclose(agg[0, 0], 10.0 * np.log10(0.055), atol=1e-3)
