import json
import numpy as np

from backend.model_cache import LeanModelCache


def test_lean_model_cache_loads_without_pytorch_and_rejects_mismatch(tmp_path):
    cache = LeanModelCache()
    cache.is_loaded = False
    cache.spatial_backend = None
    cache.load_models(load_legacy_unet=False)

    assert cache.spatial_backend is None
    assert cache.lazy_load_legacy_unet is False
    assert cache.feature_store_status == "LOADED"
    assert len(cache.segment_lookup) == 1878
    assert cache.model_status == "LOADED_XGBOOST_BOOSTER"
    assert cache.calibration_status == "LOADED"

    rss = cache.get_runtime_memory_mb()
    assert rss["telemetry_available"] is True
    assert rss["current_rss_mb"] > 0.0

    # Native NaN inference + SHAP top-3 drivers
    vec = np.full(len(cache.feature_names), np.nan, dtype=np.float32)
    vec[2] = 45.0  # rain_24h
    pred = cache.predict_segment_raw_and_calibrated(vec)
    assert pred["inference_status"] == "OK"
    assert 0.0 < pred["calibrated_probability"] < 1.0

    exp = cache.explain_segment(vec)
    assert exp["explanation_status"] == "OK"
    assert len(exp["top_risk_drivers"]) == 3

    # Calibrator version mismatch rejected
    bad_cal = tmp_path / "bad_cal.json"
    bad_cal.write_text(json.dumps({"coef_a": -1.0, "intercept_b": 0.0, "model_version": "incompatible_v99"}), encoding="utf-8")
    cache.is_loaded = False
    cache.load_models(load_legacy_unet=False, calibrator_path=bad_cal)
    assert "BLOCKED_VERSION_MISMATCH" in cache.calibration_status
    blocked_pred = cache.predict_segment_raw_and_calibrated(vec)
    assert blocked_pred["inference_status"] == "BLOCKED_CALIBRATOR_UNAVAILABLE"

    # Restore valid calibrator for subsequent tests
    cache.is_loaded = False
    cache.load_models(load_legacy_unet=False)
