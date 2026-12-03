import numpy as np
from rasterio.transform import from_origin

from ml.train_spatial_baseline import export_spatial_baseline_cog


def test_export_spatial_baseline_cog(tmp_path):
    score = np.linspace(0.05, 0.95, 256 * 256, dtype=np.float32).reshape(256, 256)
    score[0:10, 0:10] = -9999.0
    transform = from_origin(500000.0, 2750000.0, 10.0, 10.0)
    out_cog = tmp_path / "spatial_baseline_cog.tif"

    report = export_spatial_baseline_cog(
        susceptibility_score=score,
        transform=transform,
        crs="EPSG:32646",
        output_path=out_cog,
        calibrated=False,
    )
    assert out_cog.exists()
    assert report["cog_valid"] is True, f"COG errors: {report['cog_errors']}"
    assert report["nan_inf_count"] == 0
    assert report["score_semantics"] == "uncalibrated_susceptibility_score"
    assert 99.0 < report["valid_percentage"] < 100.0
