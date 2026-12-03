import asyncio
from datetime import datetime, timezone
import httpx

from backend.main import app, startup_event
from backend.routers import citizen_reports as cr_router


def test_phase4_api_inference_citizen_dedup_and_verify(tmp_path, monkeypatch):
    monkeypatch.setattr(
        cr_router,
        "report_lifecycle_store",
        cr_router.CitizenReportLifecycleStore(tmp_path / "cr_test.db"),
    )
    async def _run():
        await startup_event()
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # 1. Health endpoint
            h = await client.get("/health")
            assert h.status_code == 200
            hj = h.json()
            assert hj["status"] in ("HEALTHY", "DEGRADED")
            assert hj["model_cache"]["spatial_pytorch_loaded"] is False
            assert hj["model_cache"]["temporal_xgboost_loaded"] is True
            assert hj["model_cache"]["feature_store_segments"] == 1878
            assert hj["runtime_memory"]["telemetry_available"] is True

            # 2. Lean corridor segment inference with stale weather
            inf = await client.post(
                "/api/v1/inference/corridor-segment",
                json={
                    "segment_id": "NH37-IMPHAL-JIRIBAM-SEG-00001",
                    "window_id": f"TEST_WIN_{datetime.now(timezone.utc).timestamp()}",
                    "rain_24h": 35.0,
                    "api_7d": 50.0,
                    "weather_status": "DATA_STALE",
                    "data_age_minutes": 320.0,
                },
            )
            assert inf.status_code == 200
            ij = inf.json()
            assert ij["inference_status"] == "OK"
            assert ij["weather_status"] == "DATA_STALE"
            assert 0.0 < ij["calibrated_probability"] < 1.0
            assert len(ij["top_risk_drivers"]) == 3

            # 3. Citizen report submission + 500m/2h deduplication
            r1 = await client.post(
                "/api/v1/citizen-reports",
                json={
                    "reporter_name": "Scout Alpha",
                    "phone_number": "+91-9000000001",
                    "latitude": 24.7120,
                    "longitude": 93.6420,
                    "observation_type": "tension_crack",
                    "hazard_level": "HIGH",
                },
            )
            assert r1.status_code == 201
            r1_id = r1.json()["report_id"]

            # Independent reporter ~100m away -> linked as DUPLICATE_LINKED, corroboration_count=2
            r2 = await client.post(
                "/api/v1/citizen-reports",
                json={
                    "reporter_name": "Scout Beta",
                    "phone_number": "+91-9000000002",
                    "latitude": 24.7128,
                    "longitude": 93.6425,
                    "observation_type": "tension_crack",
                    "hazard_level": "HIGH",
                },
            )
            assert r2.status_code == 201
            assert r2.json()["lifecycle_status"] == "DUPLICATE_LINKED"
            assert r2.json()["canonical_report_id"] == r1_id
            assert r2.json()["corroboration_count"] == 2

            # 4. Unauthorized verify rejected (401/403)
            unauth = await client.post(f"/api/citizen-reports/{r1_id}/verify", json={"action": "verify"})
            assert unauth.status_code == 401

            bad_auth = await client.post(
                f"/api/citizen-reports/{r1_id}/verify",
                json={"action": "verify"},
                headers={"X-Engineer-Token": "wrong-token"},
            )
            assert bad_auth.status_code == 403

            # 5. Authorized engineer verify -> AMBER/PENDING -> RED + idempotent replay
            ok_ver = await client.post(
                f"/api/citizen-reports/{r1_id}/verify",
                json={"action": "verify", "segment_id": "NH37-IMPHAL-JIRIBAM-SEG-00001", "notes": "Confirmed on site"},
                headers={"X-Engineer-Token": "drishti-eng-token-01"},
            )
            assert ok_ver.status_code == 200
            assert ok_ver.json()["new_status"] == "VERIFIED"
            assert ok_ver.json()["alert_state"] == "RED"
            assert ok_ver.json()["actor_id"] == "field_engineer_01"

            replay = await client.post(
                f"/api/citizen-reports/{r1_id}/verify",
                json={"action": "verify", "segment_id": "NH37-IMPHAL-JIRIBAM-SEG-00001"},
                headers={"X-Engineer-Token": "drishti-eng-token-01"},
            )
            assert replay.status_code == 200
            assert replay.json()["idempotent_replay"] is True

    asyncio.run(_run())
