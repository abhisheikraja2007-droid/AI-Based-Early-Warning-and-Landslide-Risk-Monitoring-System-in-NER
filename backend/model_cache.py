"""
Lean In-Memory Model Cache for FastAPI Lifecycle (Phase 4).
- Does NOT eagerly import or load PyTorch Spatial U-Net at startup (`lazy_load_legacy_unet=False`).
- Loads only:
    1. Precomputed Phase 1 Spatial Parquet feature lookup (required columns only)
    2. Phase 3 XGBoost Booster (.json) + feature schema
    3. Phase 3 Platt Calibrator (.json) with version compatibility check
    4. SHAP / native TreeSHAP explainer
- Tracks actual process RSS via psutil (`get_runtime_memory_mb()`).
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

try:
    import psutil
except ImportError:
    psutil = None

try:
    import xgboost as xgb
except Exception:
    xgb = None

from backend.config import settings


def _measure_rss_mb() -> Optional[float]:
    if psutil is None:
        return None
    return round(psutil.Process(os.getpid()).memory_info().rss / (1024.0 * 1024.0), 3)


class LeanModelCache:
    """Singleton lean runtime cache for Phase 4 operational inference."""

    _instance = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance.is_loaded = False
            cls._instance.lazy_load_legacy_unet = False
            cls._instance.spatial_backend = None
            cls._instance.temporal_model = None
            cls._instance.temporal_booster = None
            cls._instance.shap_explainer = None
            cls._instance.shap_mode = "unavailable"
            cls._instance.rain_engine = None
            cls._instance.smap_engine = None
            cls._instance.grid_aligner = None

            cls._instance.feature_schema: Dict[str, Any] = {}
            cls._instance.feature_names: List[str] = []
            cls._instance.feature_units: Dict[str, str] = {}
            cls._instance.calibrator: Optional[Dict[str, Any]] = None
            cls._instance.calibration_status: str = "BLOCKED_MISSING_CALIBRATOR"

            cls._instance.segment_lookup: Dict[str, Dict[str, Any]] = {}
            cls._instance.feature_store_status: str = "BLOCKED_MISSING_FEATURE_STORE"
            cls._instance.model_status: str = "BLOCKED_MISSING_MODEL"
            cls._instance.model_version: str = "unknown"

            cls._instance.load_time_seconds = 0.0
            cls._instance.last_inference_utc: Optional[str] = None
            cls._instance.memory_telemetry: Dict[str, Optional[float]] = {
                "startup_rss_mb": _measure_rss_mb(),
                "post_feature_store_rss_mb": None,
                "post_model_load_rss_mb": None,
                "post_shap_rss_mb": None,
                "peak_rss_mb": _measure_rss_mb(),
            }
        return cls._instance

    def _update_peak_rss(self) -> Optional[float]:
        cur = _measure_rss_mb()
        if cur is not None:
            prev = self.memory_telemetry.get("peak_rss_mb")
            if prev is None or cur > prev:
                self.memory_telemetry["peak_rss_mb"] = cur
        return cur

    def get_runtime_memory_mb(self) -> Dict[str, Any]:
        cur = self._update_peak_rss()
        if cur is None:
            return {"telemetry_available": False, "status": "PSUTIL_UNAVAILABLE"}
        return {
            "telemetry_available": True,
            "current_rss_mb": cur,
            **self.memory_telemetry,
            "target_under_150mb": bool(cur < 150.0),
        }

    def load_spatial_feature_store(
        self,
        parquet_path: str | Path = "data/inventory/corridor_spatial_features.parquet",
    ) -> None:
        path = Path(parquet_path)
        if not path.exists():
            self.feature_store_status = "BLOCKED_MISSING_FEATURE_STORE"
            self.segment_lookup = {}
            return

        req_cols = [
            "segment_id",
            "corridor_id",
            "upslope_slope_p90",
            "upslope_twi_p90",
            "dist_to_fault_m",
            "road_cut_proximity",
            "z_vh_mean",
        ]
        df = pd.read_parquet(path, columns=req_cols)
        if not df["segment_id"].is_unique:
            self.feature_store_status = "BLOCKED_DUPLICATE_SEGMENT_ID"
            raise ValueError("Spatial Parquet contains duplicate segment_id values.")

        lookup: Dict[str, Dict[str, Any]] = {}
        for row in df.itertuples(index=False):
            lookup[str(row.segment_id)] = {
                "segment_id": str(row.segment_id),
                "corridor_id": str(row.corridor_id),
                "upslope_slope_p90": float(row.upslope_slope_p90) if pd.notna(row.upslope_slope_p90) else float("nan"),
                "upslope_twi_p90": float(row.upslope_twi_p90) if pd.notna(row.upslope_twi_p90) else float("nan"),
                "dist_to_fault_m": float(row.dist_to_fault_m) if pd.notna(row.dist_to_fault_m) else float("nan"),
                "road_cut_proximity": float(row.road_cut_proximity) if pd.notna(row.road_cut_proximity) else float("nan"),
                "z_vh_disturbance": float(row.z_vh_mean) if pd.notna(row.z_vh_mean) else float("nan"),
            }
        self.segment_lookup = lookup
        self.feature_store_status = "LOADED"
        self.memory_telemetry["post_feature_store_rss_mb"] = self._update_peak_rss()

    def load_models(
        self,
        load_legacy_unet: bool = False,
        parquet_path: str | Path = "data/inventory/corridor_spatial_features.parquet",
        xgb_path: Optional[str | Path] = None,
        calibrator_path: str | Path = "checkpoints/platt_calibrator.json",
        schema_path: str | Path = "checkpoints/temporal_engine_feature_schema.json",
    ) -> None:
        if self.is_loaded and not load_legacy_unet:
            return

        t0 = time.perf_counter()
        if self.memory_telemetry["startup_rss_mb"] is None:
            self.memory_telemetry["startup_rss_mb"] = self._update_peak_rss()

        # 1. Precomputed Spatial Parquet Lookup
        self.load_spatial_feature_store(parquet_path)

        # 2. Feature Schema
        sch_p = Path(schema_path)
        if sch_p.exists():
            self.feature_schema = json.loads(sch_p.read_text(encoding="utf-8"))
            self.feature_names = list(self.feature_schema.get("feature_names", []))
            self.feature_units = dict(self.feature_schema.get("units", {}))
            self.model_version = str(self.feature_schema.get("schema_version", "phase3_model_v1.0.0"))
        else:
            self.feature_names = [
                "rain_1h", "rain_3h", "rain_24h", "api_7d", "api_30d",
                "smap_surface_sm", "upslope_slope_p90", "upslope_twi_p90",
                "dist_to_fault_m", "road_cut_proximity", "z_vh_disturbance",
            ]
            self.model_version = "fallback_v1"

        # 3. Phase 3 XGBoost Booster (native lightweight handle)
        model_file = Path(xgb_path) if xgb_path else Path("checkpoints/landslide_temporal_xgb.json")
        if not model_file.exists():
            model_file = Path(settings.XGBOOST_TEMPORAL_MODEL_PATH)

        if xgb is not None and model_file.exists():
            booster = xgb.Booster()
            booster.load_model(str(model_file))
            self.temporal_booster = booster
            self.temporal_model = booster
            self.model_status = "LOADED_XGBOOST_BOOSTER"
        else:
            self.temporal_booster = None
            self.temporal_model = None
            self.model_status = "BLOCKED_MISSING_MODEL"

        self.memory_telemetry["post_model_load_rss_mb"] = self._update_peak_rss()

        # 4. Platt Calibrator with model/schema compatibility check
        cal_p = Path(calibrator_path)
        if cal_p.exists():
            cal_data = json.loads(cal_p.read_text(encoding="utf-8"))
            cal_model_ver = str(cal_data.get("model_version", ""))
            if self.feature_schema and cal_model_ver and cal_model_ver != self.model_version:
                self.calibrator = None
                self.calibration_status = f"BLOCKED_VERSION_MISMATCH:{cal_model_ver}!={self.model_version}"
            else:
                self.calibrator = cal_data
                self.calibration_status = "LOADED"
        else:
            self.calibrator = None
            self.calibration_status = "BLOCKED_MISSING_CALIBRATOR"

        # 5. SHAP Explainer (native XGBoost TreeSHAP / shap.TreeExplainer)
        if self.temporal_booster is not None:
            self.shap_explainer = self.temporal_booster
            self.shap_mode = "xgboost_native_treeshap"
        else:
            self.shap_explainer = None
            self.shap_mode = "unavailable"
        self.memory_telemetry["post_shap_rss_mb"] = self._update_peak_rss()

        # 6. Legacy PyTorch U-Net ONLY when explicitly requested
        if load_legacy_unet and os.path.exists(settings.PYTORCH_SPATIAL_MODEL_PATH):
            from ml.spatial_unet.inference import LandslideSpatialBackend

            self.spatial_backend = LandslideSpatialBackend(model_path=settings.PYTORCH_SPATIAL_MODEL_PATH)
            self.lazy_load_legacy_unet = True

        self.is_loaded = True
        self.load_time_seconds = time.perf_counter() - t0

    def predict_segment_raw_and_calibrated(
        self,
        feature_vector: np.ndarray,
    ) -> Dict[str, Any]:
        if self.temporal_booster is None or xgb is None:
            return {
                "inference_status": "BLOCKED_MISSING_MODEL",
                "raw_margin": None,
                "raw_probability": None,
                "calibrated_probability": None,
                "calibration_status": self.calibration_status,
            }
        if self.calibrator is None:
            return {
                "inference_status": "BLOCKED_CALIBRATOR_UNAVAILABLE",
                "raw_margin": None,
                "raw_probability": None,
                "calibrated_probability": None,
                "calibration_status": self.calibration_status,
            }

        dmat = xgb.DMatrix(feature_vector.reshape(1, -1).astype(np.float32), missing=np.nan)
        t_m0 = time.perf_counter()
        raw_margin = float(self.temporal_booster.predict(dmat, output_margin=True)[0])
        model_ms = (time.perf_counter() - t_m0) * 1000.0
        raw_prob = float(1.0 / (1.0 + np.exp(-np.clip(raw_margin, -40.0, 40.0))))

        t_c0 = time.perf_counter()
        a = float(self.calibrator["coef_a"])
        b = float(self.calibrator["intercept_b"])
        z = float(np.clip(a * raw_margin + b, -40.0, 40.0))
        cal_prob = float(np.clip(1.0 / (1.0 + np.exp(z)), 1e-7, 1.0 - 1e-7))
        cal_ms = (time.perf_counter() - t_c0) * 1000.0

        return {
            "inference_status": "OK",
            "raw_margin": raw_margin,
            "raw_probability": raw_prob,
            "calibrated_probability": cal_prob,
            "calibration_status": self.calibration_status,
            "model_ms": model_ms,
            "calibration_ms": cal_ms,
        }

    def explain_segment(self, feature_vector: np.ndarray) -> Dict[str, Any]:
        if self.temporal_booster is None or xgb is None:
            return {"explanation_status": "UNAVAILABLE", "top_risk_drivers": [], "shap_ms": 0.0}

        t_s0 = time.perf_counter()
        try:
            dmat = xgb.DMatrix(feature_vector.reshape(1, -1).astype(np.float32), missing=np.nan)
            contribs = self.temporal_booster.predict(dmat, pred_contribs=True)[0]
            shap_vals = contribs[:-1]
            expected_val = float(contribs[-1])
            shap_ms = (time.perf_counter() - t_s0) * 1000.0

            drivers = []
            for fname, fval, sval in zip(self.feature_names, feature_vector, shap_vals):
                s_float = float(sval)
                drivers.append(
                    {
                        "feature": fname,
                        "value": None if not np.isfinite(fval) else round(float(fval), 4),
                        "units": self.feature_units.get(fname, "unknown"),
                        "shap_contribution": round(s_float, 6),
                        "direction": "RISK_INCREASING" if s_float > 0 else ("RISK_REDUCING" if s_float < 0 else "NEUTRAL"),
                        "description": f"{fname} ({'increases' if s_float > 0 else 'reduces'} log-odds risk by {abs(s_float):.4f})",
                    }
                )
            drivers.sort(key=lambda d: abs(d["shap_contribution"]), reverse=True)
            return {
                "explanation_status": "OK",
                "explained_output_space": "raw_margin",
                "expected_value": expected_val,
                "top_risk_drivers": drivers[:3],
                "shap_ms": shap_ms,
            }
        except Exception as exc:
            return {
                "explanation_status": f"ERROR: {exc}",
                "top_risk_drivers": [],
                "shap_ms": (time.perf_counter() - t_s0) * 1000.0,
            }

    def predict_batch_calibrated(self, feature_rows: List[Dict[str, float]]) -> List[float]:
        if not feature_rows:
            return []
        if self.temporal_booster is None or xgb is None or self.calibrator is None:
            return [0.05] * len(feature_rows)

        mat = np.array(
            [[float(row.get(fname, float("nan"))) for fname in self.feature_names] for row in feature_rows],
            dtype=np.float32,
        )
        dmat = xgb.DMatrix(mat, missing=np.nan)
        margins = self.temporal_booster.predict(dmat, output_margin=True)
        a = float(self.calibrator["coef_a"])
        b = float(self.calibrator["intercept_b"])
        z = np.clip(a * margins + b, -40.0, 40.0)
        probs = np.clip(1.0 / (1.0 + np.exp(z)), 1e-7, 1.0 - 1e-7)
        return [float(p) for p in probs]


model_cache = LeanModelCache()
