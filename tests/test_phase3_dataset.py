from ml.temporal_engine.lead_time_dataset import (
    PHASE3_COLUMN_MAPPING,
    PHASE3_FEATURE_CONTRACT,
    parse_gsi_date_strict,
)


def test_strict_gsi_date_parsing_never_fabricates():
    dt, prec = parse_gsi_date_strict("10 Septemebr 2025")
    assert prec == "day_exact"
    assert dt.strftime("%Y-%m-%d") == "2025-09-10"

    dt2, prec2 = parse_gsi_date_strict("2024, 15 September 2025")
    assert prec2 == "day_exact"
    assert dt2.strftime("%Y-%m-%d") == "2025-09-15"

    dt3, prec3 = parse_gsi_date_strict("June 2017, 31 May 2025 at 21:00hrs")
    assert prec3 == "day_exact"
    assert dt3.strftime("%Y-%m-%d") == "2025-05-31"

    # Month-only / year-only / NA must NOT be treated as day_exact
    assert parse_gsi_date_strict("Septemebr 2025")[1] == "month_only"
    assert parse_gsi_date_strict("2018")[1] == "year_only"
    assert parse_gsi_date_strict("NA")[1] == "missing"

    assert len(PHASE3_FEATURE_CONTRACT) == 11
    assert PHASE3_COLUMN_MAPPING["z_vh_disturbance"] == "z_vh_mean"
