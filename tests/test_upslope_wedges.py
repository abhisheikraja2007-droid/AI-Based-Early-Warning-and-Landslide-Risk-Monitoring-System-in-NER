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


def test_upslope_wedge_no_downhill_contamination():
    # 60x60 grid at 10 m resolution = 600 m x 600 m.
    # Elevation slopes strictly down from North (row 0) to South (row 59):
    # Road runs East-West across row 35 (y = 2749645).
    # Rows 0..34 are UPHILL of the road; rows 36..59 are DOWNHILL of the road.
    h, w = 60, 60
    y = np.arange(h)[:, None]
    x = np.arange(w)[None, :]
    dem = (1500.0 - 5.0 * y + 0.05 * np.abs(x - 30)).astype(np.float32)
    valid_mask = np.ones((h, w), dtype=np.uint8)
    transform = from_origin(500000.0, 2750000.0, 10.0, 10.0)

    cfg = DEMConditioningConfig(use_whitebox=False, min_valid_upslope_pixels=3, segment_length_m=100.0)
    derivs = compute_terrain_derivatives(dem, valid_mask, transform, "EPSG:32646", cfg)
    d8_ptr, _ = generate_d8_pointer(dem, valid_mask, transform, "EPSG:32646", cfg)

    road_y = 2750000.0 - 35.5 * 10.0
    road_gdf = gpd.GeoDataFrame(
        [{"corridor_id": "TEST-CORR", "road_name": "Test Road", "geometry": LineString([(500100.0, road_y), (500400.0, road_y)])}],
        crs="EPSG:32646",
    )
    segs = segment_road_corridor(road_input=road_gdf, target_crs="EPSG:32646", segment_length_m=100.0)
    assert len(segs) == 3

    stats, wedge_raster = extract_upslope_wedges(segs, d8_ptr, derivs, transform, cfg)
    assert all(r["upslope_pixel_count"] > 0 for r in stats)
    # Critical check: NO downhill pixels (rows 36..59) may be included in any upslope wedge
    assert np.all(wedge_raster[36:, :] == 0), "Downhill pixels contaminated upslope wedge!"
    # Uphill pixels (rows < 35) must be captured
    assert np.any(wedge_raster[:35, :] > 0)
    # Band-specific percentiles should be populated
    assert np.isfinite(stats[0]["band1_slope_p90"])
    assert np.isfinite(stats[0]["band2_slope_p90"])
