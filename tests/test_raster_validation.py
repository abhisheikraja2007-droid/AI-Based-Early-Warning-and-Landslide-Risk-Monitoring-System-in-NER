import numpy as np
import rasterio
from rasterio.transform import from_origin

from ml.spatial_unet.raster_validation import ingest_gsi_faults, validate_raster


def test_validate_raster_good_and_missing(tmp_path):
    missing = validate_raster(tmp_path / "does_not_exist.tif")
    assert missing["valid"] is False
    assert missing["error"] == "file_missing_or_empty"

    tif_path = tmp_path / "dem.tif"
    arr = np.full((32, 32), 500.0, dtype=np.float32)
    arr[0:4, 0:4] = -9999.0
    with rasterio.open(
        tif_path,
        "w",
        driver="GTiff",
        height=32,
        width=32,
        count=1,
        dtype="float32",
        crs="EPSG:32646",
        transform=from_origin(500000.0, 2750000.0, 30.0, 30.0),
        nodata=-9999.0,
    ) as dst:
        dst.write(arr, 1)

    rep = validate_raster(tif_path, expected_crs="EPSG:32646", expected_range=(0.0, 5000.0))
    assert rep["valid"] is True
    assert rep["crs"] == "EPSG:32646"
    assert rep["bands"][0]["nan_count"] == 0


def test_ingest_gsi_faults_missing_explicit(tmp_path):
    res = ingest_gsi_faults(tmp_path / "missing_faults.geojson")
    assert res["status"] == "BLOCKED_MISSING_GSI_FAULTS"
    assert res["gdf"] is None
