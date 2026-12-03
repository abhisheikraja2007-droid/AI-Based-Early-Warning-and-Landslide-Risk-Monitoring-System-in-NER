import geopandas as gpd
import pytest
from shapely.geometry import LineString

from ml.spatial_unet.aoi_builder import build_corridor_aois, validate_corridor_geometries


def test_missing_crs_rejected():
    gdf = gpd.GeoDataFrame(
        [{"segment_id": "S1", "corridor_id": "NH37-IMPHAL-JIRIBAM", "geometry": LineString([(0, 0), (100, 0)])}]
    )
    with pytest.raises(ValueError, match="missing CRS"):
        validate_corridor_geometries(gdf)


def test_corridor_aois_separate_and_tiled():
    bundle = build_corridor_aois(
        parquet_path="data/inventory/corridor_spatial_features.parquet",
        buffer_m=3000.0,
        tile_size_m=15000.0,
        tile_overlap_m=500.0,
    )
    assert bundle["analysis_crs"] == "EPSG:32646"
    assert bundle["validation"]["segment_count"] == 1878
    assert bundle["validation"]["utm46n_justified"] is True
    aois = bundle["aois"]
    assert "NH37-IMPHAL-JIRIBAM" in aois
    assert "NH2-KOHIMA-IMPHAL" in aois
    assert aois["NH37-IMPHAL-JIRIBAM"]["segment_count"] == 890
    assert aois["NH2-KOHIMA-IMPHAL"]["segment_count"] == 988
    assert len(aois["NH37-IMPHAL-JIRIBAM"]["tiles"]) > 1
    assert len(aois["NH2-KOHIMA-IMPHAL"]["tiles"]) > 1
