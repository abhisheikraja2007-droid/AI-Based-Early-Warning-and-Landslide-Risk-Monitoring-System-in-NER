import numpy as np
from rasterio.transform import from_origin

from ml.spatial_unet.dem_conditioning import (
    DEMConditioningConfig,
    compute_terrain_derivatives,
    condition_dem,
    select_metric_crs,
)


def test_select_metric_crs_ner():
    assert select_metric_crs(93.64, 24.71) == "EPSG:32646"  # Manipur / NH-37
    assert select_metric_crs(88.61, 27.33) == "EPSG:32645"  # Sikkim
    assert select_metric_crs(96.50, 28.10) == "EPSG:32647"  # Eastern Arunachal


def test_dem_conditioning_and_derivatives():
    # 40x40 synthetic sloped hillslope (10 m resolution) with a small artificial sink
    # and a deep genuine depression.
    h, w = 40, 40
    y = np.arange(h)[:, None]
    x = np.arange(w)[None, :]
    dem = (1000.0 - 2.0 * y - 0.5 * x).astype(np.float32)

    # Artificial 1-pixel sink (depth 1.5 m)
    dem[10, 10] -= 1.5

    # Genuine deep closed depression (5x5, depth 15 m -> area 2500 m2)
    dem[25:30, 25:30] -= 15.0

    valid_mask = np.ones((h, w), dtype=np.uint8)
    valid_mask[0:2, 0:2] = 0
    dem[valid_mask == 0] = -9999.0

    transform = from_origin(500000.0, 2750000.0, 10.0, 10.0)
    cfg = DEMConditioningConfig(
        use_whitebox=True,
        preserve_depression_min_depth_m=5.0,
        preserve_depression_min_area_m2=2000.0,
    )

    cond = condition_dem(dem, valid_mask, transform, "EPSG:32646", cfg)
    c_dem = cond["conditioned_dem"]
    assert c_dem.shape == (h, w)
    assert cond["diagnostics"]["preserved_natural_depressions"] >= 1
    # Genuine deep depression should be preserved
    assert np.isclose(c_dem[27, 27], dem[27, 27], atol=1e-3)
    # Nodata must remain nodata
    assert np.all(c_dem[valid_mask == 0] == cfg.nodata_value)

    derivs = compute_terrain_derivatives(c_dem, valid_mask, transform, "EPSG:32646", cfg)
    for key in ("slope_deg", "aspect_sin", "aspect_cos", "plan_curvature", "profile_curvature", "twi", "spi", "tri"):
        arr = derivs[key]
        assert arr.dtype == np.float32
        ok = valid_mask.astype(bool)
        assert np.all(np.isfinite(arr[ok])), f"{key} has non-finite values"
        assert np.all(arr[~ok] == cfg.nodata_value), f"{key} did not propagate nodata"

    # Circular aspect norm ~ 1 on sloped terrain
    ok = valid_mask.astype(bool)
    norm = np.hypot(derivs["aspect_sin"][ok], derivs["aspect_cos"][ok])
    assert np.allclose(norm, 1.0, atol=1e-3)
    assert np.all(derivs["slope_deg"][ok] > 0.0)
