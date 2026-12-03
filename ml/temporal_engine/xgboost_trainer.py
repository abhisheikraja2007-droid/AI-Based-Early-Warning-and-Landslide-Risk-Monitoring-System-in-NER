"""
XGBoost Temporal Engine & SHAP Explainable AI Module:
Trains gradient boosted decision trees on fused multimodal features (PyTorch spatial susceptibility + IMD NetCDF rainfall + NSIDC SMAP satellite soil moisture).
Specifically targeted for the 6-to-24-hour early warning window.
Binds shap.TreeExplainer to extract primary driving factors and provide transparent, auditable early warnings.
"""

import os
import json
from pathlib import Path
from typing import Dict, List, Tuple, Optional, Any
import numpy as np
import pandas as pd
from sklearn.model_selection import StratifiedKFold, train_test_split
from sklearn.metrics import (
    roc_auc_score,
    average_precision_score,
    precision_score,
    recall_score,
    f1_score,
    classification_report,
    confusion_matrix,
)

# Feature columns defined for early warning prediction
FEATURE_NAMES = [
    "spatial_susceptibility",       # PyTorch U-Net spatial susceptibility score [0, 1]
    "rainfall_24h_mm",              # IMD NetCDF 24-hour event precipitation
    "rainfall_3d_sum_mm",           # IMD NetCDF 3-day short-term surge
    "rainfall_7d_antecedent_mm",    # IMD NetCDF 7-day cumulative antecedent rainfall
    "rainfall_api_7d",              # Antecedent Precipitation Index with drainage decay
    "rainfall_intensity_ratio",     # Ratio of 24h event to 7d daily mean
    "rainfall_acceleration_mm",     # Rainfall acceleration (24h - 7d daily mean)
    "smap_surface_sm",              # NSIDC SMAP surface volumetric soil moisture (m^3/m^3)
    "smap_rootzone_sm",             # NSIDC SMAP root-zone volumetric soil moisture (m^3/m^3)
    "smap_soil_water_index",        # NSIDC SMAP Soil Water Index [0, 1]
    "smap_saturation_ratio",        # NSIDC SMAP relative saturation ratio S_r
    "smap_pore_pressure_proxy",     # Dynamic pore-water pressure buildup index
]

TARGET_COL = "target_landslide_6_to_24h"


class LandslideTemporalXGBoostTrainer:
    """
    Trains and explains the XGBoost classifier for the 6-to-24-hour early warning horizon.
    """

    def __init__(
        self,
        output_dir: str = "checkpoints",
        n_estimators: int = 150,
        max_depth: int = 4,
        learning_rate: float = 0.05,
        random_state: int = 42,
    ):
        self.output_dir = output_dir
        self.n_estimators = n_estimators
        self.max_depth = max_depth
        self.learning_rate = learning_rate
        self.random_state = random_state

        os.makedirs(output_dir, exist_ok=True)
        self.model = None
        self.explainer = None
        self.feature_names = FEATURE_NAMES
        self.feature_importances_ = None

    def train_and_evaluate(
        self,
        df: pd.DataFrame,
        test_size: float = 0.20,
    ) -> Dict[str, Any]:
        """
        Trains XGBoost classifier with Stratified Cross-Validation and holdout testing.
        Binds shap.TreeExplainer for explainable AI.
        """
        try:
            import xgboost as xgb
            has_xgb = True
        except ImportError:
            has_xgb = False
            from sklearn.ensemble import HistGradientBoostingClassifier

        X = df[self.feature_names].values
        y = df[TARGET_COL].values

        pos_count = int(np.sum(y == 1))
        neg_count = int(np.sum(y == 0))
        scale_pos_weight = float(neg_count / max(pos_count, 1))

        print(f"\n[XGBoost Engine] Class distribution: {pos_count} Positives (Landslide in 6-24h) | {neg_count} Negatives")
        print(f"[XGBoost Engine] Applied class weighting scale_pos_weight: {scale_pos_weight:.2f}")

        # Train / Test split
        X_train, X_test, y_train, y_test = train_test_split(
            X, y, test_size=test_size, stratify=y, random_state=self.random_state
        )

        if has_xgb:
            print("[XGBoost Engine] Initializing native NVIDIA/XGBoost Classifier...")
            self.model = xgb.XGBClassifier(
                n_estimators=self.n_estimators,
                max_depth=self.max_depth,
                learning_rate=self.learning_rate,
                subsample=0.85,
                colsample_bytree=0.85,
                scale_pos_weight=scale_pos_weight,
                eval_metric=["logloss", "auc", "aucpr"],
                random_state=self.random_state,
                n_jobs=-1,
            )
            eval_set = [(X_train, y_train), (X_test, y_test)]
            self.model.fit(
                X_train,
                y_train,
                eval_set=eval_set,
                verbose=False,
            )
        else:
            print("[XGBoost Engine] Initializing HistGradientBoostingClassifier fallback...")
            class_weight = {0: 1.0, 1: scale_pos_weight}
            # Sample weights
            sample_weight = np.where(y_train == 1, scale_pos_weight, 1.0)
            self.model = HistGradientBoostingClassifier(
                max_iter=self.n_estimators,
                max_depth=self.max_depth,
                learning_rate=self.learning_rate,
                random_state=self.random_state,
            )
            self.model.fit(X_train, y_train, sample_weight=sample_weight)

        # Predict probabilities
        y_prob = self.model.predict_proba(X_test)[:, 1]
        y_pred = (y_prob >= 0.50).astype(int)

        # Evaluate performance metrics
        roc_auc = float(roc_auc_score(y_test, y_prob))
        pr_auc = float(average_precision_score(y_test, y_prob))
        precision = float(precision_score(y_test, y_pred, zero_division=0))
        recall = float(recall_score(y_test, y_pred, zero_division=0))
        f1 = float(f1_score(y_test, y_pred, zero_division=0))
        cm = confusion_matrix(y_test, y_pred).tolist()

        metrics = {
            "roc_auc": round(roc_auc, 4),
            "pr_auc": round(pr_auc, 4),
            "precision": round(precision, 4),
            "recall": round(recall, 4),
            "f1": round(f1, 4),
            "confusion_matrix": cm,
            "test_instances": len(y_test),
        }

        print("\n" + "=" * 60)
        print("XGBOOST TEMPORAL ENGINE EVALUATION (6-to-24h Lead Time)")
        print("=" * 60)
        print(f"ROC-AUC:   {metrics['roc_auc']:.4f}")
        print(f"PR-AUC:    {metrics['pr_auc']:.4f}")
        print(f"Precision: {metrics['precision']:.4f}")
        print(f"Recall:    {metrics['recall']:.4f}")
        print(f"F1-Score:  {metrics['f1']:.4f}")
        print(f"Confusion Matrix [TN, FP; FN, TP]: {cm}")
        print("=" * 60)

        # Feature importances
        if hasattr(self.model, "feature_importances_"):
            native_importances = self.model.feature_importances_
        else:
            from sklearn.inspection import permutation_importance
            perm = permutation_importance(self.model, X_test, y_test, n_repeats=5, random_state=self.random_state)
            native_importances = perm.importances_mean

        feature_rankings = sorted(
            zip(self.feature_names, native_importances),
            key=lambda x: x[1],
            reverse=True,
        )
        print("\n[Feature Importance Ranking (Gini / Gain / Permutation)]:")
        for feat, imp in feature_rankings:
            print(f"  - {feat:<28}: {imp:.4f}")

        # Bind SHAP TreeExplainer
        shap_summary = self._bind_shap_explainer(X_train, X_test, fallback_importances=native_importances)

        # Save artifacts
        if hasattr(self.model, "save_model"):
            model_save_path = os.path.join(self.output_dir, "landslide_temporal_xgboost.json")
            self.model.save_model(model_save_path)
        else:
            import joblib
            model_save_path = os.path.join(self.output_dir, "landslide_temporal_xgboost.joblib")
            joblib.dump(self.model, model_save_path)
        print(f"\n[Saved Model] Temporal model saved to: {model_save_path}")

        report_path = os.path.join(self.output_dir, "temporal_engine_metrics.json")
        with open(report_path, "w") as f:
            json.dump({
                "metrics": metrics,
                "feature_importance_gain": {f: float(i) for f, i in feature_rankings},
                "shap_global_importance": shap_summary,
                "lead_time_window": "6-to-24 hours prior to event",
                "features": self.feature_names,
            }, f, indent=2)
        print(f"[Saved Report] Metrics and explainability saved to: {report_path}")

        return {
            "metrics": metrics,
            "feature_rankings": feature_rankings,
            "shap_summary": shap_summary,
            "model_path": model_save_path,
        }

    def _bind_shap_explainer(
        self,
        X_train: np.ndarray,
        X_test: np.ndarray,
        fallback_importances: Optional[np.ndarray] = None,
    ) -> Dict[str, float]:
        """
        Binds shap.TreeExplainer directly to the trained XGBoost model.
        Extracts global mean |SHAP| values for Explainable AI (XAI).
        """
        try:
            import shap
            import shap.explainers._tree as shap_tree

            # Compatibility patch for XGBoost 3.x bracketed string base_score
            if hasattr(shap_tree, "decode_ubjson_buffer") and not getattr(shap_tree, "_is_sih_patched", False):
                orig_decode = shap_tree.decode_ubjson_buffer
                def patched_decode(fd):
                    res = orig_decode(fd)
                    try:
                        bs = res["learner"]["learner_model_param"]["base_score"]
                        if isinstance(bs, str):
                            res["learner"]["learner_model_param"]["base_score"] = float(bs.strip("[]"))
                    except Exception:
                        pass
                    return res
                shap_tree.decode_ubjson_buffer = patched_decode
                shap_tree._is_sih_patched = True

            print("\n[Explainable AI] Binding shap.TreeExplainer to native XGBoost model...")
            self.explainer = shap.TreeExplainer(self.model)
            shap_values = self.explainer.shap_values(X_test)

            # Global mean absolute SHAP value per feature
            mean_abs_shap = np.mean(np.abs(shap_values), axis=0)
            shap_ranking = sorted(
                zip(self.feature_names, mean_abs_shap),
                key=lambda x: x[1],
                reverse=True,
            )

            print("[Explainable AI] Primary Driving Factors (Mean |SHAP| Attribution):")
            for feat, val in shap_ranking:
                print(f"  * {feat:<28}: {val:.4f}")

            return {feat: float(val) for feat, val in shap_ranking}

        except ImportError:
            print("[Explainable AI Warning] SHAP package not available. Falling back to native Tree Importance.")
            if fallback_importances is not None:
                return {f: float(i) for f, i in zip(self.feature_names, fallback_importances)}
            elif hasattr(self.model, "feature_importances_"):
                return {f: float(i) for f, i in zip(self.feature_names, self.model.feature_importances_)}
            else:
                return {f: 1.0 / len(self.feature_names) for f in self.feature_names}

    def explain_instance(self, sample_dict: Dict[str, float]) -> Dict[str, Any]:
        """
        Generates local explanation for a specific early warning alert.
        Explains why the model triggered (or suppressed) an alarm for judges / emergency responders.
        """
        x_vec = np.array([[sample_dict.get(f, 0.0) for f in self.feature_names]], dtype=np.float32)
        prob = float(self.model.predict_proba(x_vec)[0, 1])

        explanation = {
            "predicted_risk_probability": round(prob, 4),
            "early_warning_status": "CRITICAL ALERT" if prob >= 0.70 else ("WARNING" if prob >= 0.50 else "NORMAL"),
            "lead_time_window": "6-to-24 hours ahead",
            "driving_factors": [],
        }

        if self.explainer is not None:
            shap_vals = self.explainer.shap_values(x_vec)[0]
            contributions = sorted(
                zip(self.feature_names, x_vec[0], shap_vals),
                key=lambda x: abs(x[2]),
                reverse=True,
            )
            for feat, val, s_val in contributions:
                direction = "INCREASED RISK" if s_val > 0 else "DECREASED RISK"
                explanation["driving_factors"].append({
                    "feature": feat,
                    "measured_value": round(float(val), 4),
                    "shap_contribution": round(float(s_val), 4),
                    "effect": direction,
                })
        else:
            for feat in self.feature_names:
                explanation["driving_factors"].append({
                    "feature": feat,
                    "measured_value": round(float(sample_dict.get(feat, 0.0)), 4),
                })

        return explanation


HYDROLOGICAL_MONOTONIC_MAP: Dict[str, int] = {
    "rain_1h": 1,
    "rain_3h": 1,
    "rain_24h": 1,
    "api_7d": 1,
    "api_30d": 1,
    "smap_surface_sm": 0,
    "upslope_slope_p90": 0,
    "upslope_twi_p90": 0,
    "dist_to_fault_m": 0,
    "road_cut_proximity": 0,
    "z_vh_disturbance": 0,
}

PHASE3_FEATURE_UNITS: Dict[str, str] = {
    "rain_1h": "mm",
    "rain_3h": "mm",
    "rain_24h": "mm",
    "api_7d": "mm",
    "api_30d": "mm",
    "smap_surface_sm": "m3/m3",
    "upslope_slope_p90": "deg",
    "upslope_twi_p90": "log(m)",
    "dist_to_fault_m": "m",
    "road_cut_proximity": "1/(m+10)",
    "z_vh_disturbance": "z-score",
}


def build_monotonic_constraints(feature_names: List[str]) -> Tuple[int, ...]:
    """Generate selective monotonic constraint tuple aligned to feature_names."""
    return tuple(int(HYDROLOGICAL_MONOTONIC_MAP.get(f, 0)) for f in feature_names)


class Phase3TemporalTrainer:
    """
    Phase 3 Selective Monotonic XGBoost Trainer + OOF Calibration + SHAP Verification.
    - Preserves native NaN routing.
    - Unweighted training by default (no silent scale_pos_weight).
    - Selective +1 monotonic constraints only on hydrological rainfall/API features.
    """

    SCHEMA_VERSION = "phase3_model_v1.0.0"

    def __init__(
        self,
        feature_names: Optional[List[str]] = None,
        n_estimators: int = 120,
        max_depth: int = 3,
        learning_rate: float = 0.05,
        random_seed: int = 42,
        model_type: str = "xgboost",
    ):
        from ml.temporal_engine.lead_time_dataset import PHASE3_FEATURE_CONTRACT

        self.feature_names = list(feature_names or PHASE3_FEATURE_CONTRACT)
        self.monotonic_constraints = build_monotonic_constraints(self.feature_names)
        self.n_estimators = n_estimators
        self.max_depth = max_depth
        self.learning_rate = learning_rate
        self.random_seed = random_seed
        self.model_type = model_type
        self.model = None

    def _make_estimator(self):
        import xgboost as xgb

        return xgb.XGBClassifier(
            n_estimators=self.n_estimators,
            max_depth=self.max_depth,
            learning_rate=self.learning_rate,
            subsample=0.85,
            colsample_bytree=0.85,
            monotone_constraints=self.monotonic_constraints,
            missing=np.nan,
            eval_metric="logloss",
            random_state=self.random_seed,
            n_jobs=1,
        )

    def fit_single(self, X_train: np.ndarray, y_train: np.ndarray):
        est = self._make_estimator()
        est.fit(X_train, y_train, verbose=False)
        self.model = est
        return est

    @staticmethod
    def predict_raw_margins(est, X: np.ndarray) -> np.ndarray:
        return np.asarray(est.predict(X, output_margin=True), dtype=np.float64)

    def verify_monotonicity(
        self,
        est,
        background_X: np.ndarray,
        sweep_steps: int = 15,
        tol: float = 1e-6,
    ) -> Dict[str, Any]:
        """Verify non-decreasing predictions for all +1 constrained hydrological features."""
        report: Dict[str, Any] = {}
        base = np.nanmedian(background_X, axis=0)
        base = np.where(np.isfinite(base), base, 0.0)

        for idx, fname in enumerate(self.feature_names):
            if self.monotonic_constraints[idx] != 1:
                continue
            grid = np.linspace(0.0, 200.0, sweep_steps, dtype=np.float32)
            X_sweep = np.tile(base, (sweep_steps, 1)).astype(np.float32)
            X_sweep[:, idx] = grid
            margins = self.predict_raw_margins(est, X_sweep)
            diffs = np.diff(margins)
            is_mono = bool(np.all(diffs >= -tol))
            report[fname] = {
                "monotonic_constraint": 1,
                "verified_non_decreasing": is_mono,
                "min_step_delta": float(diffs.min()) if diffs.size else 0.0,
                "margin_range": [float(margins.min()), float(margins.max())],
            }
        return report

    def compute_shap_with_additivity(self, est, X: np.ndarray, tol: float = 1e-3) -> Dict[str, Any]:
        import shap
        import xgboost as xgb

        try:
            explainer = shap.TreeExplainer(est)
            shap_values = np.asarray(explainer.shap_values(X), dtype=np.float64)
            base_val = float(np.atleast_1d(explainer.expected_value)[0])
        except ValueError:
            # XGBoost >=3.1 stores base_score as '[...]' which shap 0.49 fails to parse;
            # fall back to XGBoost's native exact TreeSHAP (`pred_contribs=True`).
            contribs = est.get_booster().predict(xgb.DMatrix(X, missing=np.nan), pred_contribs=True)
            shap_values = np.asarray(contribs[:, :-1], dtype=np.float64)
            base_val = float(contribs[0, -1]) if len(contribs) else 0.0

        margins = self.predict_raw_margins(est, X)
        reconstructed = base_val + np.sum(shap_values, axis=1)
        max_err = float(np.max(np.abs(reconstructed - margins))) if len(margins) else 0.0

        mean_abs = np.mean(np.abs(shap_values), axis=0) if len(shap_values) else np.zeros(len(self.feature_names))
        global_importance = {
            fname: round(float(val), 6)
            for fname, val in sorted(zip(self.feature_names, mean_abs), key=lambda x: x[1], reverse=True)
        }
        return {
            "explained_output_space": "raw_margin",
            "expected_value": base_val,
            "max_additivity_error": max_err,
            "additivity_verified": bool(max_err <= tol),
            "global_mean_abs_shap": global_importance,
            "shap_values": shap_values,
        }

    def run_spatial_oof_and_export(
        self,
        df,
        splits,
        output_dir: str | Path = "checkpoints",
        prior_shift_enabled: bool = False,
        target_prior: Optional[float] = None,
        op_threshold: float = 0.5,
    ) -> Dict[str, Any]:
        from sklearn.metrics import confusion_matrix, f1_score, precision_score, recall_score
        from ml.temporal_engine.calibration import (
            PlattCalibrator,
            apply_sld_prior_shift,
            compute_calibration_diagnostics,
        )

        out_dir = Path(output_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        valid_splits = [s for s in splits if s.status == "VALID"]
        if not valid_splits:
            return {
                "status": "BLOCKED_INSUFFICIENT_SPATIAL_SUPPORT",
                "reason": "No valid spatial CV splits with sufficient positive/negative examples.",
                "splits": [s.split_id for s in splits],
            }

        id_to_idx = {str(sid): i for i, sid in enumerate(df["sample_id"].astype(str))}
        oof_rows = []
        fold_metrics = []

        for sp in valid_splits:
            tr_idx = [id_to_idx[s] for s in sp.train_sample_ids]
            va_idx = [id_to_idx[s] for s in sp.val_sample_ids]
            X_tr = df.iloc[tr_idx][self.feature_names].to_numpy(dtype=np.float32)
            y_tr = df.iloc[tr_idx]["target_label"].to_numpy(dtype=np.int32)
            X_va = df.iloc[va_idx][self.feature_names].to_numpy(dtype=np.float32)
            y_va = df.iloc[va_idx]["target_label"].to_numpy(dtype=np.int32)

            est = self.fit_single(X_tr, y_tr)
            margins = self.predict_raw_margins(est, X_va)
            raw_probs = 1.0 / (1.0 + np.exp(-np.clip(margins, -40.0, 40.0)))

            f_diag = compute_calibration_diagnostics(y_va, raw_probs)
            fold_metrics.append({"split_id": sp.split_id, "val_corridor": sp.val_corridor, **f_diag})

            tr_prev = float(y_tr.mean())
            va_prev = float(y_va.mean())
            for local_i, row_i in enumerate(va_idx):
                oof_rows.append(
                    {
                        "sample_id": str(df.iloc[row_i]["sample_id"]),
                        "fold_id": sp.split_id,
                        "corridor_id": str(df.iloc[row_i]["corridor_id"]),
                        "true_label": int(y_va[local_i]),
                        "raw_margin": float(margins[local_i]),
                        "raw_prob": float(raw_probs[local_i]),
                        "train_prevalence": tr_prev,
                        "val_prevalence": va_prev,
                    }
                )

        oof_df = pd.DataFrame(oof_rows)
        oof_y = oof_df["true_label"].to_numpy(dtype=np.int32)
        oof_m = oof_df["raw_margin"].to_numpy(dtype=np.float64)

        calibrator = PlattCalibrator(
            model_version=self.SCHEMA_VERSION,
            feature_schema_version="phase3_dataset_v1.0.0",
        )
        calibrator.fit(oof_m, oof_y)
        cal_probs = calibrator.predict_proba(oof_m)

        sld_res = apply_sld_prior_shift(
            cal_probs,
            source_prior=calibrator.oof_positive_prevalence,
            target_prior=target_prior,
            prior_shift_enabled=prior_shift_enabled,
        )
        final_probs = sld_res["adjusted_probs"]
        pooled_diag = compute_calibration_diagnostics(oof_y, cal_probs)

        y_pred = (final_probs >= op_threshold).astype(int)
        pooled_diag["precision"] = round(float(precision_score(oof_y, y_pred, zero_division=0)), 4)
        pooled_diag["recall"] = round(float(recall_score(oof_y, y_pred, zero_division=0)), 4)
        pooled_diag["f1"] = round(float(f1_score(oof_y, y_pred, zero_division=0)), 4)
        pooled_diag["confusion_matrix"] = confusion_matrix(oof_y, y_pred, labels=[0, 1]).tolist()

        # Fit final exportable model on all available training rows
        X_all = df[self.feature_names].to_numpy(dtype=np.float32)
        y_all = df["target_label"].to_numpy(dtype=np.int32)
        final_est = self.fit_single(X_all, y_all)

        mono_check = self.verify_monotonicity(final_est, X_all)
        shap_res = self.compute_shap_with_additivity(final_est, X_all[: min(200, len(X_all))])

        # Export artifacts
        model_path = out_dir / "landslide_temporal_xgb.json"
        final_est.save_model(str(model_path))

        # Verify model reload equivalence
        import xgboost as xgb

        reloaded = xgb.XGBClassifier()
        reloaded.load_model(str(model_path))
        reload_diff = float(
            np.max(np.abs(self.predict_raw_margins(reloaded, X_all) - self.predict_raw_margins(final_est, X_all)))
        )

        cal_path = calibrator.save(
            out_dir / "platt_calibrator.json",
            prior_shift_cfg={"prior_shift_enabled": prior_shift_enabled, "target_prior": target_prior},
        )
        schema_path = out_dir / "temporal_engine_feature_schema.json"
        schema_path.write_text(
            json.dumps(
                {
                    "schema_version": self.SCHEMA_VERSION,
                    "feature_names": self.feature_names,
                    "units": {f: PHASE3_FEATURE_UNITS.get(f, "unknown") for f in self.feature_names},
                    "monotonic_constraints": dict(zip(self.feature_names, self.monotonic_constraints)),
                    "missing_value_semantics": "native_nan_preserved",
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        metrics_path = out_dir / "temporal_engine_metrics.json"
        metrics_payload = {
            "status": "COMPLETED",
            "model_type": "xgboost",
            "xgboost_version": xgb.__version__,
            "pooled_oof_diagnostics": pooled_diag,
            "per_fold_diagnostics": fold_metrics,
            "platt_parameters": {"coef_a": calibrator.coef_a, "intercept_b": calibrator.intercept_b},
            "sld_prior_shift": {
                "enabled": prior_shift_enabled,
                "source_prior": sld_res["source_prior"],
                "target_prior": sld_res["target_prior"],
                "iterations": sld_res["iterations"],
            },
            "monotonicity_verification": mono_check,
            "model_reload_max_diff": reload_diff,
        }
        metrics_path.write_text(json.dumps(metrics_payload, indent=2), encoding="utf-8")

        shap_path = out_dir / "temporal_engine_shap_summary.json"
        shap_path.write_text(
            json.dumps(
                {
                    "explained_output_space": shap_res["explained_output_space"],
                    "expected_value": shap_res["expected_value"],
                    "max_additivity_error": shap_res["max_additivity_error"],
                    "additivity_verified": shap_res["additivity_verified"],
                    "global_mean_abs_shap": shap_res["global_mean_abs_shap"],
                },
                indent=2,
            ),
            encoding="utf-8",
        )

        manifest_path = out_dir / "temporal_engine_training_manifest.json"
        manifest_path.write_text(
            json.dumps(
                {
                    "schema_version": self.SCHEMA_VERSION,
                    "random_seed": self.random_seed,
                    "sample_count": len(df),
                    "positive_prevalence": round(float(y_all.mean()), 4),
                    "unweighted_training": True,
                    "artifacts": {
                        "model": str(model_path),
                        "calibrator": str(cal_path),
                        "feature_schema": str(schema_path),
                        "metrics": str(metrics_path),
                        "shap_summary": str(shap_path),
                    },
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        return metrics_payload | {"artifacts": {"model": str(model_path), "calibrator": str(cal_path)}}

