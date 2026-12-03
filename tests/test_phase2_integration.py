from datetime import datetime, timezone
import geopandas as gpd
import numpy as np

from ml.temporal_engine.phase2_pipeline import Phase2Config, run_phase2_pipeline


def test_phase2_pipeline_integration_with_real_imd_and_phase1_parquet(tmp_path):
    out_pq = tmp_path / "corridor_temporal_features.parquet"
    out_man = tmp_path / "corridor_temporal_manifest.json"
    cfg = Phase2Config(
        output_parquet=str(out_pq),
        output_manifest=str(out_man),
    )
    res = run_phase2_pipeline(cfg=cfg, now_utc=datetime(2026, 12, 3, 4, 30, tzinfo=timezone.utc))
    assert out_pq.exists()
    assert out_man.exists()
    assert res["row_count"] == 1878
    assert res["weather_cascade"]["overall_status"] == "WEATHER_STALE"
    assert res["smap_status"] == "BLOCKED_MISSING_SMAP"

    gdf = gpd.read_parquet(out_pq)
    assert len(gdf) == 1878
    assert gdf["segment_id"].is_unique
    assert gdf.crs.to_string() == "EPSG:32646"
    # NRT rain_24h must remain NaN when IMD is stale; historical 2025 IMD & APIs are populated
    assert gdf["rain_24h"].isna().all()
    assert gdf["imd_historical_24h_mm"].notna().all()
    assert gdf["api_7d"].notna().all()
    assert gdf["api_30d"].notna().all()
    assert gdf["smap_surface_sm"].isna().all()
