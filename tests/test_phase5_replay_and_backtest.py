import asyncio
import json
import sqlite3
from pathlib import Path
import httpx

from backend.main import app, startup_event
from ml.replay_demo import build_event_inventory_2025, run_historical_backtest


def test_event_inventory_and_deterministic_isolated_backtest(tmp_path):
    # Record production alert_state.db count before replay
    prod_db = Path("data/alert_state.db")
    before_cnt = 0
    if prod_db.exists():
        with sqlite3.connect(str(prod_db)) as conn:
            before_cnt = conn.execute("SELECT COUNT(*) FROM alert_transitions").fetchone()[0]

    inv_path = tmp_path / "event_inventory_2025.json"
    inv = build_event_inventory_2025(output_path=inv_path)
    assert len(inv["events"]) == 4
    by_id = {e["event_id"]: e for e in inv["events"]}
    assert by_id["E01"]["verification_status"] == "VERIFIED"
    assert by_id["E02"]["verification_status"] == "VERIFIED"
    assert by_id["E03"]["verification_status"] == "PARTIALLY_VERIFIED"
    assert by_id["E04"]["verification_status"] == "PARTIALLY_VERIFIED"

    rep1 = run_historical_backtest(
        event_inventory_path=inv_path,
        replays_dir=tmp_path / "replays1",
        report_path=tmp_path / "rep1.json",
    )
    rep2 = run_historical_backtest(
        event_inventory_path=inv_path,
        replays_dir=tmp_path / "replays2",
        report_path=tmp_path / "rep2.json",
    )
    assert rep1["event_results"] == rep2["event_results"]
    assert rep1["aggregate_metrics"]["total_replay_frames"] == 60

    # Strict JSON compliance (no bare NaN/Infinity literals)
    raw_txt = (tmp_path / "rep1.json").read_text(encoding="utf-8")
    def _reject_non_finite(val):
        raise ValueError(f"Non-standard JSON constant: {val}")
    json.loads(raw_txt, parse_constant=_reject_non_finite)

    # Verify daily IMD never fabricated hourly rain_1h / rain_3h
    r_e01 = json.loads((tmp_path / "replays1" / "replay_2025_e01.json").read_text(encoding="utf-8"))
    ts_list = [f["timestamp"] for f in r_e01["frames"]]
    assert ts_list == sorted(ts_list)
    assert all(f["rain_1h"] is None and f["rain_3h"] is None for f in r_e01["frames"])

    # Verify production alert_state.db was untouched
    if prod_db.exists():
        with sqlite3.connect(str(prod_db)) as conn:
            after_cnt = conn.execute("SELECT COUNT(*) FROM alert_transitions").fetchone()[0]
        assert after_cnt == before_cnt


def test_replay_api_endpoints_and_pagination():
    async def _run():
        await startup_event()
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            r_list = await client.get("/api/v1/replay/historical")
            assert r_list.status_code == 200
            assert len(r_list.json()["replays"]) == 4

            r_pag = await client.get("/api/v1/replay/historical/replay_2025_e01?offset=0&limit=5")
            assert r_pag.status_code == 200
            assert len(r_pag.json()["frames"]) == 5
            assert r_pag.json()["pagination"]["total_frames"] == 15

            r_ev = await client.get("/api/v1/replay/historical/replay_2025_e01/events/E01")
            assert r_ev.status_code == 200
            assert r_ev.json()["event_id"] == "E01"

            r_rep = await client.get("/api/v1/replay/backtest-report")
            assert r_rep.status_code == 200
            assert r_rep.json()["verification_status"] == "PARTIAL"

            r_404 = await client.get("/api/v1/replay/historical/does_not_exist")
            assert r_404.status_code == 404

    asyncio.run(_run())
