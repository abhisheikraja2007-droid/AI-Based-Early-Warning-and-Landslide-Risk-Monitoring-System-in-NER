import json

from ml.spatial_unet.fetch_ner_rasters import AcquisitionConfig, run_acquisition_pipeline


def test_acquisition_dry_run_and_manifest_no_credentials(tmp_path):
    # Copy parquet path reference while writing manifest to tmp_path/inventory
    cfg = AcquisitionConfig(project_id="dummy-project", output_dir="data")
    res = run_acquisition_pipeline(cfg, dry_run=True)
    assert res["status"] == "DRY_RUN"
    assert res["analysis_crs"] == "EPSG:32646"
    assert "NH37-IMPHAL-JIRIBAM" in res["corridors"]
    assert "NH2-KOHIMA-IMPHAL" in res["corridors"]
    serialized = json.dumps(res)
    assert "token" not in serialized.lower()
    assert "secret" not in serialized.lower()
