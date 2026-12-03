from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest

from backend.database import MongoDBManager
from backend.live_weather_poller import LiveWeatherPoller, OpenMeteoAdapter
from backend.main import app
from backend.road_graph_router import CorridorRoadGraphRouter
from backend.weather_provenance import WeatherProvenance


def test_open_meteo_hourly_computation_and_provenance():
    now = datetime(2026, 6, 15, 12, 0, tzinfo=timezone.utc)
    times = [(now - timedelta(hours=h)).isoformat() for h in range(47, -1, -1)]
    precip = [1.0] * 48
    soil = [0.32] * 48

    res = OpenMeteoAdapter.compute_from_hourly(times, precip, soil, now_utc=now)
    assert res["rain_1h_mm"] == pytest.approx(1.0, abs=1e-3)
    assert res["rain_3h_mm"] == pytest.approx(3.0, abs=1e-3)
    assert res["rain_24h_mm"] == pytest.approx(24.0, abs=1e-3)
    assert res["api_7d_mm"] > 0.0
    assert res["soil_moisture_0_7cm"] == pytest.approx(0.32, abs=1e-4)
    assert OpenMeteoAdapter.PROVENANCE == WeatherProvenance.MODEL_DERIVED_DATA


def test_sqlite_citizen_reports_without_json_fallback(tmp_path: Path):
    db = MongoDBManager(sqlite_path=str(tmp_path / "cr_test.db"))
    assert not hasattr(db, "fallback_file")


@pytest.mark.asyncio
async def test_phase7_live_endpoints_and_routing():
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        w_status = await client.get("/api/v1/weather/status")
        assert w_status.status_code == 200
        assert "active_provenance" in w_status.json()

        live_geo = await client.get("/api/v1/corridors/live-geojson")
        assert live_geo.status_code == 200
        geo_data = live_geo.json()
        assert geo_data["type"] == "FeatureCollection"
        assert geo_data["metadata"]["total_segments"] == 1878
        assert len(geo_data["features"]) == 1878

        safe_res = await client.get(
            "/api/v1/routing/safe-path",
            params={
                "origin_lat": 24.8005,
                "origin_lon": 93.1205,
                "dest_lat": 24.8170,
                "dest_lon": 93.9368,
            },
        )
        assert safe_res.status_code == 200
        safe_data = safe_res.json()
        assert safe_data["route_status"] in ("SAFE_ROUTE_FOUND", "NO_SAFE_ROUTE")
        if safe_data["route_status"] == "SAFE_ROUTE_FOUND":
            assert safe_data["routing_engine"] == "DRISHTI_NETWORKX_ROAD_GRAPH"
            assert safe_data["distance_km"] > 0

        cr_live = await client.get("/api/v1/citizen-reports/live")
        assert cr_live.status_code == 200
        assert "reports" in cr_live.json()

        sp_status = await client.get("/api/v1/spatial/status")
        assert sp_status.status_code == 200


def test_road_graph_excludes_red_segments():
    router = CorridorRoadGraphRouter()
    g = router._build_graph()
    all_sids = {edata["segment_id"] for _, _, edata in g.edges(data=True) if not edata["segment_id"].startswith("CONN-")}
    tiers = {sid: "RED" for sid in all_sids}
    res = router.compute_safe_path(24.8005, 93.1205, 24.8170, 93.9368, segment_tiers=tiers)
    assert res["route_status"] == "NO_SAFE_ROUTE"
    assert res["geometry"] is None
