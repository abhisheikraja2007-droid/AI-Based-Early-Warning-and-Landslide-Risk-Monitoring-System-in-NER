import numpy as np

from ml.temporal_engine.lead_time_dataset import PHASE3_FEATURE_CONTRACT
from ml.temporal_engine.xgboost_trainer import Phase3TemporalTrainer, build_monotonic_constraints


def test_selective_monotonic_constraints_and_nan_routing():
    constraints = build_monotonic_constraints(PHASE3_FEATURE_CONTRACT)
    # First 5 (rain_1h, rain_3h, rain_24h, api_7d, api_30d) must be +1; remaining 6 must be 0
    assert constraints == (1, 1, 1, 1, 1, 0, 0, 0, 0, 0, 0)

    rng = np.random.default_rng(42)
    X = rng.normal(0.0, 1.0, size=(80, len(PHASE3_FEATURE_CONTRACT))).astype(np.float32)
    X[:, 2] = rng.uniform(0.0, 150.0, size=80)  # rain_24h
    X[:, 3] = rng.uniform(0.0, 100.0, size=80)  # api_7d
    X[:10, 0] = np.nan  # native NaN in rain_1h
    X[:10, 5] = np.nan  # native NaN in smap_surface_sm
    y = ((X[:, 2] + 0.5 * X[:, 3]) > 100.0).astype(np.int32)

    trainer = Phase3TemporalTrainer(n_estimators=40, max_depth=3, random_seed=42)
    est = trainer.fit_single(X, y)
    mono_report = trainer.verify_monotonicity(est, X)
    for fname, rep in mono_report.items():
        assert rep["verified_non_decreasing"] is True, f"Monotonicity failed for {fname}"
