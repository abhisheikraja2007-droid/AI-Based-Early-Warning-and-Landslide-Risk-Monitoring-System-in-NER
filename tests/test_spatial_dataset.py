import numpy as np

from ml.spatial_unet.dataset import (
    BINARY_MASK_CHANNELS,
    PHASE1_SPATIAL_CHANNELS,
    Phase1SpatialRasterDataset,
    compute_training_channel_stats,
)


def test_phase1_spatial_dataset_normalization_and_missing_modality():
    n_ch = len(PHASE1_SPATIAL_CHANNELS)
    rng = np.random.default_rng(12)
    train_samples = [rng.normal(10.0, 2.0, size=(n_ch, 32, 32)).astype(np.float32) for _ in range(3)]
    for s in train_samples:
        for i, name in enumerate(PHASE1_SPATIAL_CHANNELS):
            if name in BINARY_MASK_CHANNELS:
                s[i] = 1.0
        # Simulate missing SAR in sample 0
    sar_idx = PHASE1_SPATIAL_CHANNELS.index("z_vh")
    sar_mask_idx = PHASE1_SPATIAL_CHANNELS.index("sar_valid_mask")
    train_samples[0][sar_idx] = -9999.0
    train_samples[0][sar_mask_idx] = 0.0

    stats = compute_training_channel_stats(train_samples)
    # Binary masks must retain mean=0, std=1
    assert stats["means"][sar_mask_idx] == 0.0
    assert stats["stds"][sar_mask_idx] == 1.0

    ds = Phase1SpatialRasterDataset(train_samples, stats=stats)
    x0 = ds[0]
    assert x0.shape == (n_ch, 32, 32)
    # Missing SAR modality: mask == 0.0 and feature == 0.0
    assert float(x0[sar_mask_idx].max()) == 0.0
    assert float(x0[sar_idx].abs().max()) == 0.0
