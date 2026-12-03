import numpy as np
import rasterio
from rasterio.transform import from_origin

from ml.spatial_unet.raster_validation import align_raster_to_reference_grid, build_reference_grid


def test_raster_alignment_to_reference_grid(tmp_path):
    src_path = tmp_path / "src_wgs84.tif"
    dst_path = tmp_path / "aligned_32646.tif"
    arr = np.full((20, 20), 850.0, dtype=np.float32)
    with rasterio.open(
        src_path,
        "w",
        driver="GTiff",
        height=20,
        width=20,
        count=1,
        dtype="float32",
        crs="EPSG:4326",
        transform=from_origin(93.60, 24.80, 0.0003, 0.0003),
        nodata=-9999.0,
    ) as dst:
        dst.write(arr, 1)

    ref_grid = build_reference_grid((560700.0, 2742000.0, 561300.0, 2742600.0), resolution_m=30.0, crs="EPSG:32646")
    rep = align_raster_to_reference_grid(src_path, dst_path, ref_grid, is_categorical=False)
    assert rep["valid"] is True
    assert rep["crs"] == "EPSG:32646"
    assert rep["width"] == ref_grid["width"]
    assert rep["height"] == ref_grid["height"]
