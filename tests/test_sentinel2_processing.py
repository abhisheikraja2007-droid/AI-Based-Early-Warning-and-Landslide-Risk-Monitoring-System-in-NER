import numpy as np

from ml.spatial_unet.fetch_ner_rasters import derive_s2_dry_indices, mask_sentinel2_scl_and_cloudprob


def test_sentinel2_scl_cloud_masking_and_single_scaling():
    shape = (16, 16)
    bands_dn = {
        "B2": np.full(shape, 500, dtype=np.float32),
        "B3": np.full(shape, 800, dtype=np.float32),
        "B4": np.full(shape, 400, dtype=np.float32),
        "B8": np.full(shape, 4000, dtype=np.float32),
        "B11": np.full(shape, 1200, dtype=np.float32),
    }
    scl = np.full(shape, 4, dtype=np.uint8)  # Vegetation
    scl[0:4, 0:4] = 9   # High cloud
    scl[4:8, 0:4] = 3   # Cloud shadow
    scl[8:12, 0:4] = 6  # Water -> preserved separately, not cloud

    cloud_prob = np.zeros(shape, dtype=np.float32)
    cloud_prob[12:16, 0:4] = 85.0  # s2cloudless cloud

    masked = mask_sentinel2_scl_and_cloudprob(bands_dn, scl, cloud_prob=cloud_prob)
    # Scaling applied once: 4000 -> 0.40
    assert np.isclose(masked["bands"]["B8"][0, 10], 0.40, atol=1e-4)
    # Cloud & shadow masked out
    assert masked["optical_valid_mask"][0, 0] == 0
    assert masked["optical_valid_mask"][5, 0] == 0
    assert masked["optical_valid_mask"][13, 0] == 0
    # Water preserved in water_mask
    assert masked["water_mask"][9, 0] == 1
    assert masked["optical_valid_mask"][9, 0] == 1

    # Guard against double scaling
    re_masked = mask_sentinel2_scl_and_cloudprob(masked["bands"], scl)
    assert np.isclose(re_masked["bands"]["B8"][0, 10], 0.40, atol=1e-4)

    indices = derive_s2_dry_indices(masked["bands"], masked["optical_valid_mask"])
    assert np.isclose(indices["ndvi_dry"][0, 10], (0.40 - 0.04) / (0.40 + 0.04), atol=1e-4)
    assert np.isnan(indices["ndvi_dry"][0, 0])
