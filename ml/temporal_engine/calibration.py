from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
from scipy.optimize import minimize
from sklearn.metrics import average_precision_score, brier_score_loss, roc_auc_score


@dataclass
class PlattCalibrator:
    """
    Two-parameter Platt scaling on out-of-fold raw model margins f:
      p_cal = 1 / (1 + exp(A * f + B))
    """
    coef_a: float = -1.0
    intercept_b: float = 0.0
    oof_sample_count: int = 0
    oof_positive_prevalence: float = 0.0
    model_version: str = "phase3_v1.0.0"
    feature_schema_version: str = "phase3_v1.0.0"
    fitted: bool = False

    def fit(self, oof_margins: np.ndarray, oof_labels: np.ndarray) -> "PlattCalibrator":
        f = np.asarray(oof_margins, dtype=np.float64)
        y = np.asarray(oof_labels, dtype=np.float64)
        valid = np.isfinite(f) & np.isfinite(y)
        f, y = f[valid], y[valid]
        if len(y) < 5 or len(np.unique(y)) < 2:
            raise ValueError("Platt scaling requires both positive and negative OOF samples.")

        # Platt (1999) target smoothing prevents overfitting on small OOF sets
        n_pos = float(np.sum(y == 1))
        n_neg = float(np.sum(y == 0))
        t_pos = (n_pos + 1.0) / (n_pos + 2.0)
        t_neg = 1.0 / (n_neg + 2.0)
        t = np.where(y == 1, t_pos, t_neg)

        def _nll(params: np.ndarray) -> float:
            a, b = params
            z = np.clip(a * f + b, -40.0, 40.0)
            p = 1.0 / (1.0 + np.exp(z))
            p = np.clip(p, 1e-12, 1.0 - 1e-12)
            loss = -np.mean(t * np.log(p) + (1.0 - t) * np.log(1.0 - p))
            return float(loss + 1e-4 * (a ** 2 + b ** 2))

        res = minimize(_nll, x0=np.array([-1.0, 0.0]), method="BFGS")
        self.coef_a = float(res.x[0])
        self.intercept_b = float(res.x[1])
        self.oof_sample_count = int(len(y))
        self.oof_positive_prevalence = float(n_pos / len(y))
        self.fitted = True
        return self

    def predict_proba(self, margins: np.ndarray) -> np.ndarray:
        if not self.fitted:
            raise RuntimeError("PlattCalibrator must be fitted before calling predict_proba.")
        f = np.asarray(margins, dtype=np.float64)
        z = np.clip(self.coef_a * f + self.intercept_b, -40.0, 40.0)
        p = 1.0 / (1.0 + np.exp(z))
        return np.clip(p, 1e-7, 1.0 - 1e-7).astype(np.float64)

    def save(self, path: str | Path, prior_shift_cfg: Optional[Dict[str, Any]] = None) -> Path:
        out = Path(path)
        out.parent.mkdir(parents=True, exist_ok=True)
        payload = asdict(self)
        payload["sign_convention"] = "p_cal = 1 / (1 + exp(coef_a * margin + intercept_b))"
        payload["prior_shift_config"] = prior_shift_cfg or {"prior_shift_enabled": False}
        out.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        return out

    @classmethod
    def load(cls, path: str | Path) -> "PlattCalibrator":
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return cls(
            coef_a=float(data["coef_a"]),
            intercept_b=float(data["intercept_b"]),
            oof_sample_count=int(data["oof_sample_count"]),
            oof_positive_prevalence=float(data["oof_positive_prevalence"]),
            model_version=str(data.get("model_version", "phase3_v1.0.0")),
            feature_schema_version=str(data.get("feature_schema_version", "phase3_v1.0.0")),
            fitted=bool(data.get("fitted", True)),
        )


def apply_sld_prior_shift(
    calibrated_probs: np.ndarray,
    source_prior: float,
    target_prior: Optional[float] = None,
    prior_shift_enabled: bool = False,
    max_iter: int = 100,
    tol: float = 1e-6,
    already_adjusted: bool = False,
) -> Dict[str, Any]:
    """
    Saerens-Latinne-Decaestecker (SLD) EM prior-shift adjustment.
    Disabled by default (`prior_shift_enabled=False`) unless a justified target prior
    or permitted unlabeled target batch is supplied. Never applies correction twice.
    """
    p_base = np.clip(np.asarray(calibrated_probs, dtype=np.float64), 1e-7, 1.0 - 1e-7)
    if not prior_shift_enabled or already_adjusted:
        return {
            "prior_shift_enabled": False,
            "adjusted_probs": p_base,
            "unadjusted_probs": p_base,
            "source_prior": float(source_prior),
            "target_prior": float(source_prior),
            "iterations": 0,
            "converged": True,
        }

    if not (0.0 < source_prior < 1.0):
        raise ValueError(f"source_prior must be in (0, 1), got {source_prior}")

    if target_prior is not None:
        if not (0.0 < target_prior < 1.0):
            raise ValueError(f"target_prior must be in (0, 1), got {target_prior}")
        ratio_pos = target_prior / source_prior
        ratio_neg = (1.0 - target_prior) / (1.0 - source_prior)
        num = p_base * ratio_pos
        den = num + (1.0 - p_base) * ratio_neg
        adj = np.clip(num / np.maximum(den, 1e-12), 1e-7, 1.0 - 1e-7)
        return {
            "prior_shift_enabled": True,
            "adjusted_probs": adj,
            "unadjusted_probs": p_base,
            "source_prior": float(source_prior),
            "target_prior": float(target_prior),
            "iterations": 1,
            "converged": True,
        }

    # Unlabeled EM estimation of target prior
    pi_t = float(source_prior)
    converged = False
    iters = 0
    adj = p_base.copy()
    for it in range(1, max_iter + 1):
        iters = it
        ratio_pos = pi_t / source_prior
        ratio_neg = (1.0 - pi_t) / (1.0 - source_prior)
        num = p_base * ratio_pos
        den = num + (1.0 - p_base) * ratio_neg
        adj = np.clip(num / np.maximum(den, 1e-12), 1e-7, 1.0 - 1e-7)
        new_pi = float(np.clip(np.mean(adj), 1e-5, 1.0 - 1e-5))
        if abs(new_pi - pi_t) < tol:
            pi_t = new_pi
            converged = True
            break
        pi_t = new_pi

    return {
        "prior_shift_enabled": True,
        "adjusted_probs": adj,
        "unadjusted_probs": p_base,
        "source_prior": float(source_prior),
        "target_prior": float(pi_t),
        "iterations": iters,
        "converged": converged,
    }


def compute_calibration_diagnostics(
    y_true: np.ndarray,
    y_prob: np.ndarray,
    n_bins: int = 10,
) -> Dict[str, Any]:
    """Compute Brier Score, uniform-binned ECE, reliability bins, PR-AUC, and ROC-AUC."""
    y = np.asarray(y_true, dtype=np.int32)
    p = np.clip(np.asarray(y_prob, dtype=np.float64), 1e-7, 1.0 - 1e-7)
    n = len(y)
    if n == 0:
        return {"sample_count": 0, "brier_score": None, "ece": None, "bins": []}

    brier = float(brier_score_loss(y, p))
    edges = np.linspace(0.0, 1.0, n_bins + 1)
    ece = 0.0
    bins_out: List[Dict[str, Any]] = []
    for i in range(n_bins):
        lo, hi = edges[i], edges[i + 1]
        mask = (p >= lo) & (p <= hi if i == n_bins - 1 else p < hi)
        cnt = int(mask.sum())
        if cnt == 0:
            continue
        mean_p = float(p[mask].mean())
        obs_freq = float(y[mask].mean())
        ece += (cnt / n) * abs(obs_freq - mean_p)
        bins_out.append(
            {
                "bin_low": round(float(lo), 3),
                "bin_high": round(float(hi), 3),
                "count": cnt,
                "mean_predicted": round(mean_p, 4),
                "observed_frequency": round(obs_freq, 4),
            }
        )

    has_both = len(np.unique(y)) >= 2
    pr_auc = float(average_precision_score(y, p)) if has_both else None
    roc_auc = float(roc_auc_score(y, p)) if has_both else None

    return {
        "sample_count": n,
        "positive_count": int((y == 1).sum()),
        "negative_count": int((y == 0).sum()),
        "observed_prevalence": round(float(y.mean()), 4),
        "mean_predicted_prob": round(float(p.mean()), 4),
        "brier_score": round(brier, 5),
        "ece": round(float(ece), 5),
        "ece_binning": f"uniform_{n_bins}_bins",
        "pr_auc": round(pr_auc, 5) if pr_auc is not None else None,
        "roc_auc": round(roc_auc, 5) if roc_auc is not None else None,
        "bins": bins_out,
    }
