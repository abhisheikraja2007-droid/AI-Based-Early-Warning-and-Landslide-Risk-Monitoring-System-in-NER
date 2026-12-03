from datetime import datetime, timedelta, timezone
import json
import geopandas as gpd
import numpy as np

from ml.phase6_qualification import build_canonical_gsi_inventory_2018_2025
from ml.phase6_requalification import evaluate_model_eligibility
from ml.temporal_engine.weather_adapters import GPMIMERGEarlyAdapter, IMDAWSAdapter


def test_imd_aws_and_gpm_imerg_adapters():
    t_now = datetime(2025, 7, 15, 12, 0, tzinfo=timezone.utc)
    aws = IMDAWSAdapter.parse_records(
        [
            {
                "station_id": "IMPHAL_AWS_01",
                "observation_time": "2025-07-15T11:30:00+00:00",
                "rainfall_value": 14.5,
                "unit": "mm",
                "latitude": 24.81,
                "longitude": 93.94,
            }
        ],
        now_utc=t_now,
    )
    assert aws[0].qc_status == "VALID"
    assert aws[0].rainfall_mm == 14.5

    gpm = GPMIMERGEarlyAdapter.parse_records(
        [
            {
                "cell_id": "GPM_01",
                "observation_time": "2025-07-15T11:00:00+00:00",
                "available_time": "2025-07-15T11:30:00+00:00",
                "rainfall_value": 20.0,  # mm/hr -> 10.0 mm in 30-min slot
                "unit": "mm/hr",
                "latitude": 24.75,
                "longitude": 93.65,
            },
            {
                "cell_id": "GPM_STALE",
                "observation_time": "2025-07-15T04:00:00+00:00",
                "available_time": "2025-07-15T05:00:00+00:00",
                "rainfall_value": 5.0,
                "unit": "mm/hr",
                "latitude": 24.75,
                "longitude": 93.65,
            },
        ],
        now_utc=t_now,
    )
    assert gpm[0].qc_status == "VALID"
    assert np.isclose(gpm[0].rainfall_mm, 10.0)
    assert "DATA_STALE" in gpm[1].qc_status


def test_canonical_gsi_2018_2025_and_eligibility(tmp_path):
    out_pq = tmp_path / "gsi_2018_2025.parquet"
    out_rep = tmp_path / "inv_rep.json"
    rep = build_canonical_gsi_inventory_2018_2025(output_parquet=out_pq, quality_report_path=out_rep)
    assert out_pq.exists()
    assert rep["corridor_2018_2025_records"] > 10
    gdf = gpd.read_parquet(out_pq)
    assert gdf.crs.to_string() == "EPSG:32646"
    assert "VERIFIED" in set(gdf["verification_status"])

    elig = evaluate_model_eligibility()
    assert elig["decision"] == "RETAIN_CHAMPION"
    assert elig["eligible_for_challenger_training"] is False
