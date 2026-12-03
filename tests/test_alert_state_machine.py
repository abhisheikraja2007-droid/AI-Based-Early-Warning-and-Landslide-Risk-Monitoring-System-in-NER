from datetime import datetime, timedelta, timezone

from backend.alert_state_machine import AlertEvaluationInput, AlertStateMachine


class SpyNotifier:
    def __init__(self):
        self.calls = []

    def send_red_dispatch(self, transition_id: str, segment_id: str, corridor_id: str, reason: str):
        self.calls.append((transition_id, segment_id))
        return {"dispatched": True, "status": "SENT_TEST", "transition_id": transition_id}


def _inp(seg: str, win: str, ts: datetime, p: float, weather: str = "WEATHER_VALID", **kw):
    return AlertEvaluationInput(
        segment_id=seg,
        corridor_id="NH37-IMPHAL-JIRIBAM",
        window_id=win,
        observation_timestamp=ts,
        model_version="phase3_v1",
        calibrated_probability=p,
        weather_status=weather,
        **kw,
    )


def test_four_tier_states_hysteresis_and_recovery(tmp_path):
    spy = SpyNotifier()
    sm = AlertStateMachine(db_path=tmp_path / "alert.db", notification_adapter=spy)
    t0 = datetime(2025, 7, 15, 0, 0, tzinfo=timezone.utc)

    # GREEN < 0.35
    r1 = sm.evaluate_window(_inp("SEG1", "W1", t0, 0.20))
    assert r1["alert_state"] == "GREEN"

    # YELLOW at 0.35
    r2 = sm.evaluate_window(_inp("SEG1", "W2", t0 + timedelta(hours=1), 0.35))
    assert r2["alert_state"] == "YELLOW"

    # Single high-risk window (>= 0.65) -> YELLOW (not RED)
    r3 = sm.evaluate_window(_inp("SEG1", "W3", t0 + timedelta(hours=2), 0.72))
    assert r3["alert_state"] == "YELLOW"
    assert len(spy.calls) == 0

    # Duplicate window rejected
    r_dup = sm.evaluate_window(_inp("SEG1", "W3", t0 + timedelta(hours=2), 0.72))
    assert r_dup["status"] == "DUPLICATE_WINDOW_REJECTED"

    # Out-of-order window rejected
    r_ooo = sm.evaluate_window(_inp("SEG1", "W2_LATE", t0 + timedelta(minutes=30), 0.90))
    assert r_ooo["status"] == "OUT_OF_ORDER_WINDOW_REJECTED"

    # Stale weather must NOT count toward hysteresis or downgrade
    r_stale = sm.evaluate_window(_inp("SEG1", "W4_STALE", t0 + timedelta(hours=3), 0.80, weather="DATA_STALE"))
    assert r_stale["alert_state"] == "YELLOW"

    # Second consecutive valid high-risk window -> RED + 1 dispatch
    r4 = sm.evaluate_window(_inp("SEG1", "W5", t0 + timedelta(hours=4), 0.75))
    assert r4["alert_state"] == "RED"
    assert len(spy.calls) == 1

    # Single low window does NOT immediately drop RED -> GREEN
    r5 = sm.evaluate_window(_inp("SEG1", "W6", t0 + timedelta(hours=5), 0.10))
    assert r5["alert_state"] == "RED"

    # Second consecutive low window -> recovers to GREEN
    r6 = sm.evaluate_window(_inp("SEG1", "W7", t0 + timedelta(hours=6), 0.10))
    assert r6["alert_state"] == "GREEN"


def test_cloudburst_override_and_amber_hil(tmp_path):
    sm = AlertStateMachine(db_path=tmp_path / "alert2.db")
    t0 = datetime(2025, 7, 15, 0, 0, tzinfo=timezone.utc)

    # Stale rainfall cannot trigger cloudburst
    r_stale_cb = sm.evaluate_window(
        _inp("SEG2", "W1", t0, 0.40, weather="DATA_STALE", rain_3h_mm=70.0, high_susceptibility=True)
    )
    assert r_stale_cb["alert_state"] != "RED"

    # Valid cloudburst 3h > 50 mm + high susceptibility -> RED
    r_cb = sm.evaluate_window(
        _inp("SEG2", "W2", t0 + timedelta(hours=1), 0.40, weather="WEATHER_VALID", rain_3h_mm=55.0, high_susceptibility=True)
    )
    assert r_cb["alert_state"] == "RED"

    # AMBER gate: P_cal >= 0.50 + qualifying tension_crack -> AMBER (never RED without verification)
    r_amb = sm.evaluate_window(
        _inp("SEG3", "W1", t0, 0.55, qualifying_amber_report_id="REP1", qualifying_amber_category="tension_crack")
    )
    assert r_amb["alert_state"] == "AMBER"

    # Engineer confirmation -> RED
    r_eng = sm.evaluate_window(
        _inp("SEG3", "W2", t0 + timedelta(hours=1), None, weather="ENGINEER_OVERRIDE", engineer_confirmed_report_id="REP1", engineer_actor_id="eng_01")
    )
    assert r_eng["alert_state"] == "RED"

    # Dismissing AMBER report does NOT clear independent RED
    d_out = sm.resolve_amber_dismissal("SEG3", "NH37-IMPHAL-JIRIBAM", "REP1", "eng_01", "duplicate")
    assert d_out["alert_state"] == "RED"
