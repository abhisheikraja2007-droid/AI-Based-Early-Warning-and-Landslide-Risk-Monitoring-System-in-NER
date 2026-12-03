import geopandas as gpd
import pytest
from shapely.geometry import LineString

from ml.temporal_engine.spatial_cv import (
    chainage_blocked_splits,
    leave_one_corridor_out_splits,
    verify_min_distance_m,
)


def _make_synthetic_corridor_gdf():
    rows = []
    # Two corridors separated by 10 km, each with 20 segments spaced 500 m apart
    for c_idx, (cid, y_off) in enumerate([("NH37-IMPHAL-JIRIBAM", 2740000.0), ("NH2-KOHIMA-IMPHAL", 2755000.0)]):
        for i in range(20):
            x0 = 500000.0 + i * 500.0
            rows.append(
                {
                    "sample_id": f"{cid}_S{i:02d}",
                    "corridor_id": cid,
                    "event_group_id": f"G_{cid}_{i:02d}",
                    "chainage_start_m": float(i * 500.0),
                    "target_label": 1 if i % 4 == 0 else 0,
                    "geometry": LineString([(x0, y_off), (x0 + 100.0, y_off)]),
                }
            )
    return gpd.GeoDataFrame(rows, crs="EPSG:32646")


def test_spatial_cv_buffer_exclusion_and_min_distance():
    gdf = _make_synthetic_corridor_gdf()
    loco = leave_one_corridor_out_splits(gdf, buffer_m=2000.0)
    assert len(loco["splits"]) == 2
    for sp in loco["splits"]:
        assert sp.status == "VALID"
        assert sp.min_measured_distance_m >= 2000.0

    ch = chainage_blocked_splits(gdf, n_blocks=4, buffer_m=2000.0)
    assert len(ch["splits"]) == 4
    for sp in ch["splits"]:
        tr = gdf[gdf["sample_id"].isin(sp.train_sample_ids)]
        va = gdf[gdf["sample_id"].isin(sp.val_sample_ids)]
        min_d, ok = verify_min_distance_m(list(tr.geometry), list(va.geometry), required_min_m=2000.0)
        assert ok, f"Buffer violated: {min_d}"
        assert len(sp.excluded_sample_ids) > 0


def test_unknown_crs_rejected():
    gdf = _make_synthetic_corridor_gdf().set_crs(None, allow_override=True)
    with pytest.raises(ValueError, match="missing a known metric CRS|known metric CRS"):
        leave_one_corridor_out_splits(gdf)
