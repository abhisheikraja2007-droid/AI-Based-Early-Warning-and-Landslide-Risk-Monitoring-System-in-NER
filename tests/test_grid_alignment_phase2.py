import geopandas as gpd
import numpy as np
import pytest
from shapely.geometry import LineString

from ml.temporal_engine.grid_alignment import CorridorSpatiotemporalAligner


def test_grid_alignment_crs_bilinear_nearest_and_nodata():
    lats = np.array([24.5, 24.75, 25.0], dtype=np.float64)
    lons = np.array([93.5, 93.75, 94.0], dtype=np.float64)
    grid = np.array(
        [
            [10.0, 20.0, 30.0],
            [20.0, 30.0, 40.0],
            [30.0, 40.0, np.nan],
        ],
        dtype=np.float32,
    )

    # Missing CRS rejected
    bad_gdf = gpd.GeoDataFrame([{"segment_id": "S1", "geometry": LineString([(93.6, 24.6), (93.65, 24.65)])}])
    with pytest.raises(ValueError, match="missing CRS"):
        CorridorSpatiotemporalAligner.sample_regular_grid(grid, lats, lons, bad_gdf)

    # Bilinear on valid cell vs nodata-adjacent cell
    seg_gdf = gpd.GeoDataFrame(
        [
            {"segment_id": "S_VALID", "geometry": LineString([(93.625, 24.625), (93.625, 24.625)])},
            {"segment_id": "S_NODATA", "geometry": LineString([(93.875, 24.875), (93.875, 24.875)])},
        ],
        crs="EPSG:4326",
    ).to_crs("EPSG:32646")

    res_bi = CorridorSpatiotemporalAligner.sample_regular_grid(grid, lats, lons, seg_gdf, method="bilinear")
    assert np.isclose(res_bi["values"][0], 20.0, atol=1e-3)
    assert np.isnan(res_bi["values"][1])  # Does NOT interpolate across NaN cell

    # Categorical nearest-neighbor
    res_nn = CorridorSpatiotemporalAligner.sample_regular_grid(grid, lats, lons, seg_gdf, is_categorical=True)
    assert res_nn["method"] == "nearest"
    assert np.isfinite(res_nn["values"][0])
