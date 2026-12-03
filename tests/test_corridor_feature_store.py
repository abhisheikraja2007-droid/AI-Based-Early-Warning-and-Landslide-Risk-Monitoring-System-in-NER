from datetime import datetime, timezone
import geopandas as gpd
import numpy as np
from rasterio.transform import from_origin
from shapely.geometry import LineString

from ml.spatial_unet.dem_conditioning import (
    DEMConditioningConfig,
    compute_terrain_derivatives,
    extract_upslope_wedges,
    generate_d8_pointer,
    segment_road_corridor,
)
from ml.spatial_unet.geospatial_features import (
    build_corridor_feature_store,
    composite_sentinel2_stack,
)


def test_optical_temporal_cutoff_and_parquet_feature_store(tmp_path):
    t1 = datetime(2025, 1, 15, tzinfo=timezone.utc)
    t2 = datetime(2025, 12, 15, tzinfo=timezone.utc)  # Future relative to cutoff
    shape = (40, 40)
    scenes = [
        {
            "timestamp": t1,
            "blue": np.full(shape, 0.05, dtype=np.float32),
            "green": np.full(shape, 0.08, dtype=np.float32),
            "red": np.full(shape, 0.04, dtype=np.float32),
            "nir": np.full(shape, 0.40, dtype=np.float32),
            "swir1": np.full(shape, 0.12, dtype=np.float32),
        },
        {
            "timestamp": t2,
            "blue": np.full(shape, 0.20, dtype=np.float32),
            "green": np.full(shape, 0.20, dtype=np.float32),
            "red": np.full(shape, 0.20, dtype=np.float32),
            "nir": np.full(shape, 0.20, dtype=np.float32),
            "swir1": np.full(shape, 0.20, dtype=np.float32),
        },
    ]
    opt = composite_sentinel2_stack(scenes, cutoff_date=datetime(2025, 3, 1, tzinfo=timezone.utc))
    assert opt["scenes_used"] == 1
    assert np.all(opt["ndvi"] > 0.7)

    # Integration with DEM + Corridor Feature Store
    y = np.arange(40)[:, None]
    dem = np.broadcast_to(1200.0 - 4.0 * y, shape).astype(np.float32).copy()
    valid_mask = np.ones(shape, dtype=np.uint8)
    transform = from_origin(500000.0, 2750000.0, 10.0, 10.0)
    cfg = DEMConditioningConfig(use_whitebox=False, min_valid_upslope_pixels=3)
    derivs = compute_terrain_derivatives(dem, valid_mask, transform, "EPSG:32646", cfg)
    d8_ptr, _ = generate_d8_pointer(dem, valid_mask, transform, "EPSG:32646", cfg)

    road_gdf = gpd.GeoDataFrame(
        [{"corridor_id": "NH37-TEST", "road_name": "NH-37", "geometry": LineString([(500050.0, 2749750.0), (500350.0, 2749750.0)])}],
        crs="EPSG:32646",
    )
    segs = segment_road_corridor(road_input=road_gdf, target_crs="EPSG:32646", segment_length_m=100.0)
    upslope_recs, _ = extract_upslope_wedges(segs, d8_ptr, derivs, transform, cfg)

    faults_gdf = gpd.GeoDataFrame(
        [{"geometry": LineString([(500000.0, 2749900.0), (500400.0, 2749900.0)])}],
        crs="EPSG:32646",
    )
    out_parquet = tmp_path / "corridor_spatial_features.parquet"
    gdf = build_corridor_feature_store(
        segments_gdf=segs,
        upslope_records=upslope_recs,
        output_path=out_parquet,
        optical_result=opt,
        faults_gdf=faults_gdf,
        transform=transform,
    )
    assert out_parquet.exists()
    assert len(gdf) == len(segs)
    assert gdf["segment_id"].is_unique
    assert gdf["ndvi_mean"].notnull().all()
    assert gdf["dist_to_fault_m"].notnull().all()
