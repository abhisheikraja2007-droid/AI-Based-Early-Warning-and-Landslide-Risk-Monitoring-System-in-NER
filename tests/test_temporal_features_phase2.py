from datetime import date, datetime, timedelta, timezone
import numpy as np

from ml.temporal_engine.temporal_features import compute_api_features, compute_short_term_rainfall


def test_short_term_rainfall_no_double_count_and_missing():
    t0 = datetime(2025, 7, 15, 12, 0, tzinfo=timezone.utc)
    recs = [
        {"timestamp": t0, "rainfall_mm": 10.0, "qc_status": "VALID"},
        {"timestamp": t0, "rainfall_mm": 10.0, "qc_status": "VALID"},  # duplicate timestamp
        {"timestamp": t0 - timedelta(hours=1), "rainfall_mm": 5.0, "qc_status": "VALID"},
        {"timestamp": t0 - timedelta(hours=2), "rainfall_mm": 3.0, "qc_status": "VALID"},
    ]
    res = compute_short_term_rainfall(recs, t0)
    assert res["rain_1h"] == 10.0
    assert res["rain_3h"] == 18.0
    assert np.isnan(res["rain_24h"])  # only 3/24 hours -> below 18/24 coverage


def test_api_7d_and_30d_formulas_and_missing_days():
    ref = date(2025, 7, 31)
    # Complete 30-day uniform 10 mm/day (plus k=0=999 mm which MUST be excluded)
    daily = {ref - timedelta(days=k): 10.0 for k in range(1, 31)}
    daily[ref] = 999.0  # incomplete current day

    res = compute_api_features(daily, ref)
    expected_7d = sum(10.0 * np.exp(-0.15 * k) for k in range(1, 8))
    expected_30d = sum(10.0 * np.exp(-0.05 * k) for k in range(1, 31))
    assert np.isclose(res["api_7d"], expected_7d, rtol=1e-4)
    assert np.isclose(res["api_30d"], expected_30d, rtol=1e-4)
    assert res["api_7d_coverage"] == 1.0
    assert res["api_30d_coverage"] == 1.0

    # Zero rainfall across all valid days -> 0.0
    zeros = {ref - timedelta(days=k): 0.0 for k in range(1, 31)}
    res_z = compute_api_features(zeros, ref)
    assert res_z["api_7d"] == 0.0
    assert res_z["api_30d"] == 0.0

    # Missing multiple consecutive days below threshold -> NaN
    sparse = {ref - timedelta(days=k): 10.0 for k in range(1, 4)}  # only 3/7 days
    res_s = compute_api_features(sparse, ref)
    assert np.isnan(res_s["api_7d"])
    assert np.isnan(res_s["api_30d"])
