"""
Main Execution Script for Feature Fusion & XGBoost Temporal Engine.
Constructs targeted 6-to-24-hour lead-time dataset:
  1. PyTorch spatial susceptibility aligned onto IMD 0.25° grid
  2. Dynamic rolling features from IMD NetCDF (24h event rain & 7d antecedent summation)
  3. NASA/NSIDC SMAP satellite soil moisture proxy
  4. XGBoost Classifier trained on 6-to-24-hour early warning window
  5. shap.TreeExplainer binding for transparent XAI
"""

import sys
import os
import argparse
import pandas as pd

current_dir = os.path.dirname(os.path.abspath(__file__))
root_dir = os.path.abspath(os.path.join(current_dir, ".."))
if current_dir not in sys.path:
    sys.path.insert(0, current_dir)
if root_dir not in sys.path:
    sys.path.insert(0, root_dir)

try:
    from ml.temporal_engine.lead_time_dataset import LandslideLeadTimeDatasetBuilder
    from ml.temporal_engine.xgboost_trainer import LandslideTemporalXGBoostTrainer
except ImportError:
    from temporal_engine.lead_time_dataset import LandslideLeadTimeDatasetBuilder
    from temporal_engine.xgboost_trainer import LandslideTemporalXGBoostTrainer


def run_pipeline(
    gsi_path: str = "data/inventory/landslide_inventory.csv" if os.path.exists("data/inventory/landslide_inventory.csv") else "landslide_inventory.csv",
    nc_path: str = "data/rainfall/RF25_ind2025_rfp25.nc" if os.path.exists("data/rainfall/RF25_ind2025_rfp25.nc") else "RF25_ind2025_rfp25.nc",
    spatial_model_path: str = "checkpoints/landslide_spatial_unet_best.pt",
    output_dir: str = "checkpoints",
    dataset_cache_path: str = "data/inventory/fused_landslide_leadtime_dataset.csv" if os.path.exists("data/inventory/fused_landslide_leadtime_dataset.csv") else "fused_landslide_leadtime_dataset.csv",
    rebuild_dataset: bool = False,
):
    print("=" * 80)
    print("LANDSLIDE FEATURE FUSION & XGBOOST TEMPORAL ENGINE")
    print("Target Lead Time: 6-to-24 Hours Ahead of Trigger Event")
    print("=" * 80)

    # Step 1: Build or load fused tabular dataset
    if os.path.exists(dataset_cache_path) and not rebuild_dataset:
        print(f"\n[Step 1] Loading cached fused dataset from: {dataset_cache_path}")
        fused_df = pd.read_csv(dataset_cache_path)
    else:
        print("\n[Step 1] Building multimodal fused dataset from GSI inventory, IMD NetCDF, and SMAP proxy...")
        builder = LandslideLeadTimeDatasetBuilder(
            gsi_csv_path=gsi_path,
            nc_rainfall_path=nc_path,
            spatial_model_path=spatial_model_path,
        )
        fused_df = builder.build_fused_dataset(target_year=2025, negative_ratio=3.0)
        fused_df.to_csv(dataset_cache_path, index=False)
        print(f"[Step 1] Fused dataset saved to: {dataset_cache_path}")

    # Step 2: Display dataset summary and correlation
    print(f"\n[Step 2] Dataset Shape: {fused_df.shape}")
    print("\nFeature Summary Statistics (Grouped by Landslide Target):")
    summary_cols = [
        "spatial_susceptibility",
        "rainfall_24h_mm",
        "rainfall_7d_antecedent_mm",
        "smap_surface_sm",
        "smap_rootzone_sm",
        "smap_saturation_ratio",
    ]
    print(fused_df.groupby("target_landslide_6_to_24h")[summary_cols].mean().round(4))

    # Step 3: Train XGBoost Classifier on 6-24h window
    print("\n[Step 3] Training XGBoost Classifier on 6-to-24h Early Warning Horizon...")
    trainer = LandslideTemporalXGBoostTrainer(
        output_dir=output_dir,
        n_estimators=150,
        max_depth=4,
        learning_rate=0.05,
    )
    results = trainer.train_and_evaluate(fused_df, test_size=0.20)

    # Step 4: Test Explainable AI on a representative early warning alert
    print("\n[Step 4] Demonstrating SHAP TreeExplainer on a High-Risk Verification Alert:")
    pos_sample = fused_df[fused_df["target_landslide_6_to_24h"] == 1].iloc[0].to_dict()
    explanation = trainer.explain_instance(pos_sample)

    print(f"\nAlert Status:             {explanation['early_warning_status']}")
    print(f"Predicted Risk Probability: {explanation['predicted_risk_probability'] * 100:.1f}%")
    print(f"Lead Time Window:           {explanation['lead_time_window']}")
    print("\nTop Contributing Factors to Alert Decision:")
    for f in explanation["driving_factors"][:5]:
        effect = f.get('effect', '')
        shap_val = f.get('shap_contribution', 0.0)
        print(f"  * {f['feature']:<28} = {f['measured_value']:<8} (SHAP: {shap_val:+.4f} -> {effect})")

    print("\n" + "=" * 80)
    print("[SUCCESS] Feature Fusion & XGBoost Temporal Engine pipeline complete!")
    print("=" * 80)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="DRISHTI-NER Phase 3 Temporal Engine CLI")
    parser.add_argument("--dry-run", action="store_true", help="Inspect GSI & Phase 2 inventory without training")
    parser.add_argument("--validate-only", action="store_true", help="Validate exported Phase 3 model artifacts")
    parser.add_argument("--force-recompute", action="store_true", help="Rebuild Phase 3 dataset and retrain")
    parser.add_argument("--model", type=str, default="xgboost", choices=["xgboost", "lightgbm"])
    parser.add_argument("--spatial-buffer-m", type=float, default=2000.0)
    parser.add_argument("--validation-strategy", type=str, default="both", choices=["corridor", "chainage", "both"])
    parser.add_argument("--random-seed", type=int, default=42)
    parser.add_argument("--disable-prior-shift", action="store_true", default=True)
    parser.add_argument("--legacy", action="store_true", help="Run legacy 2025 fused CSV pipeline")
    default_gsi = os.path.join(root_dir, "data", "inventory", "landslide_inventory.csv") if os.path.exists(os.path.join(root_dir, "data", "inventory", "landslide_inventory.csv")) else "landslide_inventory.csv"
    default_nc = os.path.join(root_dir, "data", "rainfall", "RF25_ind2025_rfp25.nc") if os.path.exists(os.path.join(root_dir, "data", "rainfall", "RF25_ind2025_rfp25.nc")) else "RF25_ind2025_rfp25.nc"
    parser.add_argument("--gsi_path", type=str, default=default_gsi)
    parser.add_argument("--nc_path", type=str, default=default_nc)
    parser.add_argument("--spatial_model", type=str, default="checkpoints/landslide_spatial_unet_best.pt")
    parser.add_argument("--output_dir", type=str, default="checkpoints")
    parser.add_argument("--rebuild", action="store_true", default=False)
    args = parser.parse_args()

    if args.legacy:
        run_pipeline(
            gsi_path=args.gsi_path,
            nc_path=args.nc_path,
            spatial_model_path=args.spatial_model,
            output_dir=args.output_dir,
            rebuild_dataset=args.rebuild,
        )
        sys.exit(0)

    import json
    from pathlib import Path
    import geopandas as gpd
    from ml.temporal_engine.lead_time_dataset import Phase3LeadTimeDatasetBuilder
    from ml.temporal_engine.spatial_cv import (
        chainage_blocked_splits,
        leave_one_corridor_out_splits,
        save_split_manifest,
    )
    from ml.temporal_engine.xgboost_trainer import Phase3TemporalTrainer

    ds_path = Path("data/processed/landslide_lead_time_dataset.parquet")
    if args.dry_run:
        builder = Phase3LeadTimeDatasetBuilder(gsi_csv_path=args.gsi_path, imd_nc_path=args.nc_path)
        res = builder.build(output_path=str(ds_path), random_seed=args.random_seed)
        print(json.dumps({"status": "DRY_RUN", "dataset_audit": res}, indent=2, default=str))
        sys.exit(0)

    if args.validate_only:
        checks = {
            p: Path(p).exists()
            for p in [
                "checkpoints/landslide_temporal_xgb.json",
                "checkpoints/platt_calibrator.json",
                "checkpoints/temporal_engine_feature_schema.json",
                "checkpoints/temporal_engine_split_manifest.json",
            ]
        }
        print(json.dumps({"status": "VALIDATION_ONLY", "artifacts": checks}, indent=2))
        sys.exit(0)

    builder = Phase3LeadTimeDatasetBuilder(gsi_csv_path=args.gsi_path, imd_nc_path=args.nc_path)
    ds_res = builder.build(output_path=str(ds_path), random_seed=args.random_seed)
    if ds_res.get("status") != "COMPLETED":
        print(json.dumps(ds_res, indent=2))
        sys.exit(0)

    gdf = gpd.read_parquet(ds_path)
    splits = []
    if args.validation_strategy in ("corridor", "both"):
        splits.extend(leave_one_corridor_out_splits(gdf, buffer_m=args.spatial_buffer_m)["splits"])
    if args.validation_strategy in ("chainage", "both"):
        splits.extend(chainage_blocked_splits(gdf, n_blocks=5, buffer_m=args.spatial_buffer_m)["splits"])

    save_split_manifest(splits, random_seed=args.random_seed)
    trainer = Phase3TemporalTrainer(random_seed=args.random_seed, model_type=args.model)
    out = trainer.run_spatial_oof_and_export(
        gdf,
        splits,
        output_dir=args.output_dir,
        prior_shift_enabled=not args.disable_prior_shift,
    )
    print(json.dumps(out, indent=2, default=str))
