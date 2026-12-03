import numpy as np

from ml.temporal_engine.calibration import (
    PlattCalibrator,
    apply_sld_prior_shift,
    compute_calibration_diagnostics,
)


def test_platt_calibrator_and_sld_prior_shift(tmp_path):
    rng = np.random.default_rng(7)
    y = np.array([0] * 80 + [1] * 20, dtype=np.int32)
    margins = np.where(y == 1, rng.normal(1.5, 0.7, size=100), rng.normal(-1.5, 0.7, size=100))

    cal = PlattCalibrator().fit(margins, y)
    probs = cal.predict_proba(margins)
    assert np.all((probs > 0.0) & (probs < 1.0))

    diag = compute_calibration_diagnostics(y, probs, n_bins=5)
    assert 0.0 <= diag["brier_score"] <= 0.25
    assert diag["pr_auc"] > 0.7

    # Save & reload equivalence
    cal_path = tmp_path / "platt_calibrator.json"
    cal.save(cal_path)
    cal2 = PlattCalibrator.load(cal_path)
    assert np.allclose(cal2.predict_proba(margins), probs, atol=1e-7)

    # SLD disabled by default
    sld_off = apply_sld_prior_shift(probs, source_prior=0.2, prior_shift_enabled=False)
    assert np.allclose(sld_off["adjusted_probs"], probs)

    # SLD enabled with lower operational target prior shifts probabilities down
    sld_on = apply_sld_prior_shift(probs, source_prior=0.2, target_prior=0.05, prior_shift_enabled=True)
    assert sld_on["adjusted_probs"].mean() < probs.mean()
