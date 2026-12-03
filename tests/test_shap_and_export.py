import geopandas as gpd
import numpy as np
from shapely.geometry import LineString

from ml.temporal_engine.lead_time_dataset import PHASE3_FEATURE_CONTRACT
from ml.temporal_engine.spatial_cv import leave_one_corridor_out_splits
from ml.temporal_engine.xgboost_trainer import Phase3TemporalTrainer


def test_oof_export_shap_additivity_and_reload(tmp_path):
    rng = np.random.default_rng(123)
    rows = []
    for cid, y_off in [("NH37-IMPHAL-JIRIBAM", 2740000.0), ("NH2-KOHIMA-IMPHAL", 2755000.0)]:
        for i in range(24):
            x0 = 500000.0 + i * 500.0
            r24 = float(rng.uniform(0.0, 140.0))
            a7 = float(rng.uniform(0.0, 90.0))
            y_lbl = 1 if (r24 + 0.5 * a7) > 105.0 else 0
            rows.append(
                {
                    "sample_id": f"{cid}_{i:02d}",
                    "corridor_id": cid,
                    "event_group_id": f"EVT_{cid}_{i:02d}",
                    "chainage_start_m": float(i * 500.0),
                    "target_label": y_lbl,
                    "geometry": LineString([(x0, y_off), (x0 + 100.0, y_off)]),
                    "rain_1h": np.nan,
                    "rain_3h": np.nan,
                    "rain_24h": r24,
                    "api_7d": a7,
                    "api_30d": a7 * 1.4,
                    "smap_surface_sm": np.nan,
                    "upslope_slope_p90": float(rng.uniform(10.0, 40.0)),
                    "upslope_twi_p90": float(rng.uniform(3.0, 9.0)),
                    "dist_to_fault_m": float(rng.uniform(100.0, 5000.0)),
                    "road_cut_proximity": 0.1,
                    "z_vh_disturbance": np.nan,
                }
            )
    gdf = gpd.GeoDataFrame(rows, crs="EPSG:32646")
    splits = leave_one_corridor_out_splits(gdf, buffer_m=2000.0)["splits"]

    trainer = Phase3TemporalTrainer(n_estimators=30, max_depth=3, random_seed=42)
    out = trainer.run_spatial_oof_and_export(gdf, splits, output_dir=tmp_path)
    assert out["status"] == "COMPLETED"
    assert out["model_reload_max_diff"] < 1e-5
    assert (tmp_path / "landslide_temporal_xgb.json").exists()
    assert (tmp_path / "platt_calibrator.json").exists()
    assert (tmp_path / "temporal_engine_shap_summary.json").exists()

    import json

    shap_sum = json.loads((tmp_path / "temporal_engine_shap_summary.json").read_text(encoding="utf-8"))
    assert shap_sum["additivity_verified"] is True
    assert shap_sum["explained_output_space"] == "raw_margin"
