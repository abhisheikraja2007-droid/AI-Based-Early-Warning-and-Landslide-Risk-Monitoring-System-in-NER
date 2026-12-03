from datetime import datetime, timedelta, timezone
import numpy as np

from ml.spatial_unet.sar_disturbance import (
    SARAcquisition,
    SARDisturbanceConfig,
    compute_forest_reference_stats,
    compute_vh_disturbance,
)


def test_forest_reference_zero_dispersion_and_min_pixels():
    vh = np.full((30, 30), -12.0, dtype=np.float32)
    valid = np.ones((30, 30), dtype=np.uint8)
    forest = np.ones((30, 30), dtype=bool)
    cfg = SARDisturbanceConfig(forest_ring_radius_m=50.0, pixel_size_m=10.0, min_reference_pixels=20, statistical_domain="db")

    stats = compute_forest_reference_stats(vh, valid, forest, config=cfg)
    # Constant VH -> sigma clamped to min_sigma_db (no zero division)
    assert np.all(stats["sigma_forest_1km"] >= cfg.min_sigma_db)

    # Sparse forest mask -> NaN where valid_reference_pixel_count < min_reference_pixels
    sparse_forest = np.zeros((30, 30), dtype=bool)
    sparse_forest[15, 15] = True
    stats_sparse = compute_forest_reference_stats(vh, valid, sparse_forest, config=cfg)
    assert np.isnan(stats_sparse["mu_forest_1km"][15, 15])


def test_two_pass_sar_disturbance_and_orbit_consistency():
    rng = np.random.default_rng(7)
    h, w = 40, 40
    t0 = datetime(2025, 6, 1, tzinfo=timezone.utc)
    dem = np.full((h, w), 500.0, dtype=np.float32)

    def make_scene(idx: int, orbit: str, rel_orb: int, disturbed: bool) -> SARAcquisition:
        # Linear power ~ 0.06 (-12.2 dB) background; disturbed patch drops to 0.008 (-21 dB)
        arr = rng.normal(0.06, 0.004, size=(h, w)).clip(0.002, 0.5).astype(np.float32)
        if disturbed:
            arr[18:24, 18:24] = 0.006
        return SARAcquisition(
            acquisition_id=f"S1_{idx}",
            timestamp=t0 + timedelta(days=12 * idx),
            orbit_direction=orbit,
            relative_orbit=rel_orb,
            vh=arr,
            unit="linear_power",
            nominal_incidence_deg=np.full((h, w), 38.0, dtype=np.float32),
            azimuth_deg=190.0,
        )

    acqs = [
        make_scene(0, "DESCENDING", 41, False),
        make_scene(1, "DESCENDING", 41, True),
        make_scene(2, "DESCENDING", 41, True),
        # Single-pass spike in ASCENDING orbit should NOT trigger 2-pass confirmation
        make_scene(3, "ASCENDING", 114, True),
    ]
    cfg = SARDisturbanceConfig(forest_ring_radius_m=100.0, pixel_size_m=10.0, min_reference_pixels=30, z_vh_threshold=-2.5)
    res = compute_vh_disturbance(acqs, dem=dem, config=cfg)
    assert res["status"] == "COMPLETED"
    assert res["indicator_semantics"] == "potential_sar_disturbance"
    assert res["two_pass_confirmed_pixels"] > 0
    assert res["sar_disturbance_mask"][20, 20] == 1
    assert res["sar_disturbance_mask"][5, 5] == 0
