from __future__ import annotations

import json
import sqlite3
import threading
import uuid
import numpy as np
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Protocol


VALID_STATES = ("GREEN", "YELLOW", "AMBER", "RED")
QUALIFYING_AMBER_CATEGORIES = {"tension_crack", "rockfall"}
STALE_OR_MISSING_WEATHER = {"DATA_STALE", "WEATHER_UNAVAILABLE", "WEATHER_STALE", "MISSING_SOURCE"}


class NotificationAdapter(Protocol):
    def send_red_dispatch(self, transition_id: str, segment_id: str, corridor_id: str, reason: str) -> Dict[str, Any]:
        ...


class DefaultNotificationAdapter:
    """Safe offline/log notification adapter; never sends external SMS during tests."""

    def send_red_dispatch(self, transition_id: str, segment_id: str, corridor_id: str, reason: str) -> Dict[str, Any]:
        return {
            "dispatched": False,
            "status": "NOTIFICATION_ADAPTER_DRY_MODE",
            "transition_id": transition_id,
            "segment_id": segment_id,
        }


@dataclass
class AlertEvaluationInput:
    segment_id: str
    corridor_id: str
    window_id: str
    observation_timestamp: datetime
    model_version: str
    calibrated_probability: Optional[float]
    weather_status: str
    rain_1h_mm: Optional[float] = None
    rain_3h_mm: Optional[float] = None
    high_susceptibility: bool = False
    qualifying_amber_report_id: Optional[str] = None
    qualifying_amber_category: Optional[str] = None
    engineer_confirmed_report_id: Optional[str] = None
    engineer_actor_id: Optional[str] = None


class AlertStateMachine:
    """
    Deterministic, SQLite-persisted 4-tier operational alert state machine:
      GREEN -> YELLOW -> AMBER (HIL gate) -> RED (Critical dispatch).
    """

    def __init__(
        self,
        db_path: str | Path = "data/alert_state.db",
        notification_adapter: Optional[NotificationAdapter] = None,
        yellow_threshold: float = 0.35,
        amber_threshold: float = 0.50,
        red_threshold: float = 0.65,
        cloudburst_3h_mm: float = 50.0,
        cloudburst_1h_mm: float = 25.0,
        recovery_low_windows_required: int = 2,
    ):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self.notifier = notification_adapter or DefaultNotificationAdapter()
        self.yellow_threshold = yellow_threshold
        self.amber_threshold = amber_threshold
        self.red_threshold = red_threshold
        self.cloudburst_3h_mm = cloudburst_3h_mm
        self.cloudburst_1h_mm = cloudburst_1h_mm
        self.recovery_low_windows_required = recovery_low_windows_required
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS alert_segment_state (
                    segment_id TEXT PRIMARY KEY,
                    corridor_id TEXT NOT NULL,
                    current_state TEXT NOT NULL,
                    consecutive_high_windows INTEGER NOT NULL DEFAULT 0,
                    consecutive_low_windows INTEGER NOT NULL DEFAULT 0,
                    engineer_confirmed_red INTEGER NOT NULL DEFAULT 0,
                    active_amber_report_id TEXT,
                    last_window_id TEXT,
                    last_observation_ts TEXT,
                    last_reason TEXT,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS alert_observations (
                    segment_id TEXT NOT NULL,
                    window_id TEXT NOT NULL,
                    corridor_id TEXT NOT NULL,
                    observation_ts TEXT NOT NULL,
                    model_version TEXT NOT NULL,
                    calibrated_prob REAL,
                    weather_status TEXT NOT NULL,
                    alert_state TEXT NOT NULL,
                    PRIMARY KEY (segment_id, window_id)
                );
                CREATE TABLE IF NOT EXISTS alert_transitions (
                    transition_id TEXT PRIMARY KEY,
                    segment_id TEXT NOT NULL,
                    corridor_id TEXT NOT NULL,
                    previous_state TEXT NOT NULL,
                    new_state TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    window_id TEXT,
                    calibrated_prob REAL,
                    weather_status TEXT,
                    report_id TEXT,
                    actor_id TEXT,
                    model_version TEXT,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS notification_dispatch_log (
                    transition_id TEXT PRIMARY KEY,
                    segment_id TEXT NOT NULL,
                    status TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    dispatched_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_obs_seg_ts ON alert_observations(segment_id, observation_ts);
                CREATE INDEX IF NOT EXISTS idx_trans_seg ON alert_transitions(segment_id, created_at);
                """
            )

    def get_segment_state(self, segment_id: str) -> Optional[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM alert_segment_state WHERE segment_id = ?", (segment_id,)
            ).fetchone()
            return dict(row) if row else None

    def get_active_tier_counts(self) -> Dict[str, int]:
        counts = {s: 0 for s in VALID_STATES}
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT current_state, COUNT(*) AS cnt FROM alert_segment_state GROUP BY current_state"
            ).fetchall()
            for r in rows:
                counts[str(r["current_state"])] = int(r["cnt"])
        return counts

    def get_transitions(self, segment_id: str) -> List[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM alert_transitions WHERE segment_id = ? ORDER BY created_at ASC",
                (segment_id,),
            ).fetchall()
            return [dict(r) for r in rows]

    def _is_weather_valid_for_override(self, weather_status: str) -> bool:
        return weather_status not in STALE_OR_MISSING_WEATHER and not weather_status.startswith("BLOCKED_")

    def _dispatch_red_idempotent(
        self, conn: sqlite3.Connection, transition_id: str, segment_id: str, corridor_id: str, reason: str
    ) -> Dict[str, Any]:
        existing = conn.execute(
            "SELECT * FROM notification_dispatch_log WHERE transition_id = ?", (transition_id,)
        ).fetchone()
        if existing:
            return {"status": "ALREADY_DISPATCHED", "transition_id": transition_id}

        try:
            res = self.notifier.send_red_dispatch(transition_id, segment_id, corridor_id, reason)
        except Exception as exc:
            res = {"dispatched": False, "status": f"NOTIFICATION_FAILED: {exc}"}

        conn.execute(
            """
            INSERT INTO notification_dispatch_log (transition_id, segment_id, status, payload_json, dispatched_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                transition_id,
                segment_id,
                str(res.get("status", "UNKNOWN")),
                json.dumps(res),
                datetime.now(timezone.utc).isoformat(),
            ),
        )
        return res

    def evaluate_window(self, inp: AlertEvaluationInput) -> Dict[str, Any]:
        ts = inp.observation_timestamp
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        else:
            ts = ts.astimezone(timezone.utc)
        ts_iso = ts.isoformat()
        now_iso = datetime.now(timezone.utc).isoformat()

        with self._lock, self._connect() as conn:
            # Reject duplicate window submissions
            dup = conn.execute(
                "SELECT * FROM alert_observations WHERE segment_id = ? AND window_id = ?",
                (inp.segment_id, inp.window_id),
            ).fetchone()
            if dup is not None:
                cur = conn.execute(
                    "SELECT * FROM alert_segment_state WHERE segment_id = ?", (inp.segment_id,)
                ).fetchone()
                return {
                    "status": "DUPLICATE_WINDOW_REJECTED",
                    "segment_id": inp.segment_id,
                    "window_id": inp.window_id,
                    "alert_state": cur["current_state"] if cur else dup["alert_state"],
                    "alert_reason": "Duplicate observation window rejected.",
                }

            cur_row = conn.execute(
                "SELECT * FROM alert_segment_state WHERE segment_id = ?", (inp.segment_id,)
            ).fetchone()
            prev_state = cur_row["current_state"] if cur_row else "GREEN"
            consec_high = int(cur_row["consecutive_high_windows"]) if cur_row else 0
            consec_low = int(cur_row["consecutive_low_windows"]) if cur_row else 0
            eng_confirmed_red = bool(cur_row["engineer_confirmed_red"]) if cur_row else False
            last_ts_str = cur_row["last_observation_ts"] if cur_row else None

            # Out-of-order window check
            if last_ts_str is not None:
                last_ts = datetime.fromisoformat(last_ts_str)
                if ts < last_ts:
                    return {
                        "status": "OUT_OF_ORDER_WINDOW_REJECTED",
                        "segment_id": inp.segment_id,
                        "window_id": inp.window_id,
                        "alert_state": prev_state,
                        "alert_reason": f"Out-of-order window ({ts_iso} < {last_ts_str}) rejected.",
                    }

            weather_valid = self._is_weather_valid_for_override(inp.weather_status)
            p_cal = inp.calibrated_probability
            p_valid = p_cal is not None and np.isfinite(p_cal) if "np" in globals() else (p_cal is not None)

            # Stale weather guard: never silently downgrade an active alert on stale/missing weather
            if not weather_valid and prev_state in ("YELLOW", "AMBER", "RED") and inp.engineer_confirmed_report_id is None:
                conn.execute(
                    """
                    INSERT INTO alert_observations
                    (segment_id, window_id, corridor_id, observation_ts, model_version, calibrated_prob, weather_status, alert_state)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (inp.segment_id, inp.window_id, inp.corridor_id, ts_iso, inp.model_version, p_cal, inp.weather_status, prev_state),
                )
                return {
                    "status": "PRESERVED_ACTIVE_ALERT_ON_STALE_WEATHER",
                    "segment_id": inp.segment_id,
                    "window_id": inp.window_id,
                    "alert_state": prev_state,
                    "alert_reason": f"Weather status {inp.weather_status}; preserved active {prev_state} state without advancing hysteresis.",
                }

            # Evaluate 2-window hysteresis only on valid observation windows
            if weather_valid and p_valid:
                if p_cal >= self.red_threshold:
                    consec_high += 1
                    consec_low = 0
                elif p_cal < self.yellow_threshold:
                    consec_high = 0
                    consec_low += 1
                else:
                    consec_high = 0
                    consec_low = 0

            # Priority 1: Valid RED cloudburst override
            cloudburst_3h = (
                weather_valid
                and inp.high_susceptibility
                and inp.rain_3h_mm is not None
                and inp.rain_3h_mm > self.cloudburst_3h_mm
            )
            cloudburst_1h = (
                weather_valid
                and inp.high_susceptibility
                and inp.rain_1h_mm is not None
                and inp.rain_1h_mm > self.cloudburst_1h_mm
            )
            qualifying_amber = (
                p_valid
                and p_cal >= self.amber_threshold
                and inp.qualifying_amber_report_id is not None
                and (inp.qualifying_amber_category in QUALIFYING_AMBER_CATEGORIES)
            )

            new_state = prev_state
            reason = "Normal baseline conditions."
            report_id = None
            actor_id = None

            if cloudburst_3h or cloudburst_1h:
                new_state = "RED"
                reason = (
                    f"RED CLOUDBURST OVERRIDE: rain_3h={inp.rain_3h_mm}mm, rain_1h={inp.rain_1h_mm}mm "
                    f"with high-susceptibility segment."
                )
            # Priority 2: Sustained 2-window high probability
            elif consec_high >= 2:
                new_state = "RED"
                reason = f"RED SUSTAINED: P_cal={p_cal:.4f} >= {self.red_threshold} for {consec_high} consecutive valid windows."
            # Priority 3: Authorized engineer confirmation of AMBER report
            elif inp.engineer_confirmed_report_id is not None and inp.engineer_actor_id is not None:
                new_state = "RED"
                eng_confirmed_red = True
                report_id = inp.engineer_confirmed_report_id
                actor_id = inp.engineer_actor_id
                reason = f"RED ENGINEER CONFIRMED: Report {report_id} verified by {actor_id}."
            # Priority 4: Qualifying AMBER report
            elif qualifying_amber:
                if prev_state == "RED" and eng_confirmed_red:
                    new_state = "RED"
                    reason = "Preserved engineer-confirmed RED."
                else:
                    new_state = "AMBER"
                    report_id = inp.qualifying_amber_report_id
                    reason = f"AMBER HIL GATE: P_cal={p_cal:.4f} >= {self.amber_threshold} with qualifying {inp.qualifying_amber_category} report {report_id}."
            # Priority 5: YELLOW watch (including single high-risk window)
            elif p_valid and p_cal >= self.yellow_threshold:
                if prev_state == "RED" and (eng_confirmed_red or consec_low < self.recovery_low_windows_required):
                    new_state = "RED"
                    reason = f"RED retained during recovery/confirmation hold (P_cal={p_cal:.4f})."
                else:
                    new_state = "YELLOW"
                    reason = (
                        f"YELLOW WATCH (single high-risk window): P_cal={p_cal:.4f} >= {self.red_threshold}"
                        if p_cal >= self.red_threshold
                        else f"YELLOW WATCH: {self.yellow_threshold} <= P_cal={p_cal:.4f} < {self.red_threshold}."
                    )
            # Priority 6: GREEN / Recovery
            else:
                if prev_state == "RED":
                    if eng_confirmed_red:
                        new_state = "RED"
                        reason = "Engineer-confirmed RED retained until explicit resolution."
                    elif consec_low < self.recovery_low_windows_required:
                        new_state = "RED"
                        reason = f"RED recovery hold ({consec_low}/{self.recovery_low_windows_required} low windows)."
                    else:
                        new_state = "GREEN"
                        reason = f"Recovered to GREEN after {consec_low} consecutive low-risk windows."
                else:
                    new_state = "GREEN"
                    reason = f"GREEN: P_cal={p_cal:.4f} < {self.yellow_threshold}." if p_valid else "GREEN: baseline."

            conn.execute(
                """
                INSERT INTO alert_observations
                (segment_id, window_id, corridor_id, observation_ts, model_version, calibrated_prob, weather_status, alert_state)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (inp.segment_id, inp.window_id, inp.corridor_id, ts_iso, inp.model_version, p_cal, inp.weather_status, new_state),
            )

            conn.execute(
                """
                INSERT INTO alert_segment_state
                (segment_id, corridor_id, current_state, consecutive_high_windows, consecutive_low_windows,
                 engineer_confirmed_red, active_amber_report_id, last_window_id, last_observation_ts, last_reason, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(segment_id) DO UPDATE SET
                    corridor_id=excluded.corridor_id,
                    current_state=excluded.current_state,
                    consecutive_high_windows=excluded.consecutive_high_windows,
                    consecutive_low_windows=excluded.consecutive_low_windows,
                    engineer_confirmed_red=excluded.engineer_confirmed_red,
                    active_amber_report_id=excluded.active_amber_report_id,
                    last_window_id=excluded.last_window_id,
                    last_observation_ts=excluded.last_observation_ts,
                    last_reason=excluded.last_reason,
                    updated_at=excluded.updated_at
                """,
                (
                    inp.segment_id,
                    inp.corridor_id,
                    new_state,
                    consec_high,
                    consec_low,
                    1 if eng_confirmed_red else 0,
                    report_id if new_state == "AMBER" else None,
                    inp.window_id,
                    ts_iso,
                    reason,
                    now_iso,
                ),
            )

            transition_id = None
            notif_res = None
            if new_state != prev_state or cur_row is None:
                transition_id = str(uuid.uuid4())
                conn.execute(
                    """
                    INSERT INTO alert_transitions
                    (transition_id, segment_id, corridor_id, previous_state, new_state, reason, window_id,
                     calibrated_prob, weather_status, report_id, actor_id, model_version, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        transition_id,
                        inp.segment_id,
                        inp.corridor_id,
                        prev_state,
                        new_state,
                        reason,
                        inp.window_id,
                        p_cal,
                        inp.weather_status,
                        report_id,
                        actor_id,
                        inp.model_version,
                        now_iso,
                    ),
                )
                if new_state == "RED":
                    notif_res = self._dispatch_red_idempotent(conn, transition_id, inp.segment_id, inp.corridor_id, reason)

            return {
                "status": "EVALUATED",
                "segment_id": inp.segment_id,
                "window_id": inp.window_id,
                "previous_state": prev_state,
                "alert_state": new_state,
                "alert_reason": reason,
                "consecutive_high_windows": consec_high,
                "consecutive_low_windows": consec_low,
                "transition_id": transition_id,
                "notification": notif_res,
            }

    def resolve_amber_dismissal(
        self,
        segment_id: str,
        corridor_id: str,
        report_id: str,
        actor_id: str,
        dismiss_reason: str,
    ) -> Dict[str, Any]:
        """
        Re-evaluate segment after an AMBER report is dismissed.
        Never clears an independent RED condition.
        """
        now_iso = datetime.now(timezone.utc).isoformat()
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                "SELECT * FROM alert_segment_state WHERE segment_id = ?", (segment_id,)
            ).fetchone()
            if cur is None:
                return {"segment_id": segment_id, "alert_state": "GREEN", "transition_id": None}

            prev_state = cur["current_state"]
            if prev_state == "RED":
                return {
                    "segment_id": segment_id,
                    "alert_state": "RED",
                    "transition_id": None,
                    "note": "Independent RED state preserved after AMBER report dismissal.",
                }

            if prev_state == "AMBER":
                transition_id = str(uuid.uuid4())
                new_state = "YELLOW"
                reason = f"AMBER report {report_id} dismissed by {actor_id}: {dismiss_reason}"
                conn.execute(
                    """
                    UPDATE alert_segment_state
                    SET current_state = ?, active_amber_report_id = NULL, last_reason = ?, updated_at = ?
                    WHERE segment_id = ?
                    """,
                    (new_state, reason, now_iso, segment_id),
                )
                conn.execute(
                    """
                    INSERT INTO alert_transitions
                    (transition_id, segment_id, corridor_id, previous_state, new_state, reason,
                     report_id, actor_id, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (transition_id, segment_id, corridor_id, prev_state, new_state, reason, report_id, actor_id, now_iso),
                )
                return {"segment_id": segment_id, "alert_state": new_state, "transition_id": transition_id}

            return {"segment_id": segment_id, "alert_state": prev_state, "transition_id": None}

    def get_all_states(self) -> Dict[str, Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT segment_id, current_state, last_reason, updated_at FROM alert_segment_state"
            ).fetchall()
        return {
            str(r["segment_id"]): {
                "alert_state": str(r["current_state"]),
                "last_reason": r["last_reason"],
                "updated_at": r["updated_at"],
            }
            for r in rows
        }
