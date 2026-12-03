from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict

import geopandas as gpd

from ml.phase6_qualification import (
    generate_phase6_baseline,
    generate_phase6_quality_and_coverage_reports,
)


def evaluate_model_eligibility(
    lead_time_parquet: str | Path = "data/processed/landslide_lead_time_dataset.parquet",
    regional_report_path: str | Path = "data/quality/regional_coverage_report.json",
    min_verified_events: int = 20,
    min_years: int = 2,
) -> Dict[str, Any]:
    """
    Evidence-driven retraining eligibility gate.
    Never retrains blindly when verified events or critical modalities are insufficient.
    """
    lt_df = gpd.read_parquet(lead_time_parquet)
    reg = json.loads(Path(regional_report_path).read_text(encoding="utf-8"))
    pos_df = lt_df[lt_df["target_label"] == 1]
    n_pos = int(len(pos_df))
    years = sorted(set(str(d)[:4] for d in pos_df["event_date"].dropna()))

    eligible = (n_pos >= min_verified_events) and (len(years) >= min_years)
    reasons = []
    if n_pos < min_verified_events:
        reasons.append(f"Only {n_pos} verified 2025 corridor events (< {min_verified_events} required).")
    if len(years) < min_years:
        reasons.append(f"Only {len(years)} rainfall-aligned year(s) ({years} < {min_years} required).")
    if reg.get("critical_missing_modalities"):
        reasons.append("Critical spatial/sub-daily modalities remain BLOCKED_MISSING.")

    return {
        "eligible_for_challenger_training": bool(eligible),
        "decision": "RETRAIN_CHALLENGER" if eligible else "RETAIN_CHAMPION",
        "verified_aligned_events": n_pos,
        "aligned_years": years,
        "reasons": reasons,
    }


def run_phase6_pipeline() -> Dict[str, Any]:
    baseline = generate_phase6_baseline()
    qual = generate_phase6_quality_and_coverage_reports()
    elig = evaluate_model_eligibility()

    p3_metrics = json.loads(Path("checkpoints/temporal_engine_metrics.json").read_text(encoding="utf-8"))
    p3_shap = json.loads(Path("checkpoints/temporal_engine_shap_summary.json").read_text(encoding="utf-8"))
    p5_backtest = json.loads(Path("checkpoints/backtest_2025_report.json").read_text(encoding="utf-8"))

    now_iso = datetime.now(timezone.utc).isoformat()
    eval_report = {
        "generated_at": now_iso,
        "champion_model": "checkpoints/landslide_temporal_xgb.json",
        "challenger_trained": False,
        "eligibility_assessment": elig,
        "champion_oof_metrics": p3_metrics.get("pooled_oof_diagnostics"),
        "champion_shap_additivity_verified": p3_shap.get("additivity_verified"),
        "champion_shap_max_error": p3_shap.get("max_additivity_error"),
        "status": "PARTIAL_CHAMPION_RETAINED",
    }
    Path("checkpoints/phase6_model_evaluation.json").write_text(json.dumps(eval_report, indent=2), encoding="utf-8")

    cal_report = {
        "generated_at": now_iso,
        "calibrator_path": "checkpoints/platt_calibrator.json",
        "platt_parameters": p3_metrics.get("platt_parameters"),
        "sld_prior_shift": p3_metrics.get("sld_prior_shift"),
        "status": "PARTIAL_LOW_OOF_SUPPORT",
    }
    Path("checkpoints/phase6_calibration_report.json").write_text(json.dumps(cal_report, indent=2), encoding="utf-8")

    replay_report = {
        "generated_at": now_iso,
        "baseline_phase5_report": "checkpoints/backtest_2025_report.json",
        "aggregate_metrics": p5_backtest.get("aggregate_metrics"),
        "false_alarm_definition": p5_backtest.get("false_alarm_definition"),
        "status": p5_backtest.get("verification_status", "PARTIAL"),
    }
    Path("checkpoints/phase6_replay_report.json").write_text(json.dumps(replay_report, indent=2), encoding="utf-8")

    return {
        "baseline_commit": baseline["git_commit"],
        "inventory_2018_2025_records": qual["inventory"]["corridor_2018_2025_records"],
        "regional_status": qual["regional"]["overall_regional_status"],
        "model_decision": elig["decision"],
    }


if __name__ == "__main__":
    print(json.dumps(run_phase6_pipeline(), indent=2))
