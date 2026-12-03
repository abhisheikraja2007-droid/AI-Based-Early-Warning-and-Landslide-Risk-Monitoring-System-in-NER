from ml.temporal_engine.lead_time_dataset import Phase3LeadTimeDatasetBuilder


def test_phase3_real_gsi_inventory_alignment(tmp_path):
    out_pq = tmp_path / "landslide_lead_time_dataset.parquet"
    builder = Phase3LeadTimeDatasetBuilder()
    res = builder.build(output_path=str(out_pq), target_year=2025, match_radius_m=3000.0)
    assert res["status"] == "COMPLETED"
    # Forensics established 5 day-exact 2025 GSI records within 3 km of NH-37 & NH-2
    assert res["verified_events"] >= 4
    assert res["positive_samples"] == res["verified_events"]
    assert res["crs"] == "EPSG:32646"
