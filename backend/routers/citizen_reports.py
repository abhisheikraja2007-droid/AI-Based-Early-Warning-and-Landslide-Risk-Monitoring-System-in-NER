"""
Citizen Data Ingestion & Field-Engineer Verification Router (Phase 4).
- Spatial-temporal deduplication in EPSG:32646 (500 m radius, 2-hour window).
- Preserves all original submissions and links duplicates to canonical reports.
- Authorized Field-Engineer verification endpoint (`POST /{report_id}/verify`).
"""

from __future__ import annotations

import base64
import os
import sqlite3
import threading
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query, status
from pyproj import Transformer

from backend.alert_state_machine import AlertEvaluationInput, AlertStateMachine
from backend.config import settings
from backend.corridors import alert_state_machine
from backend.database import db_manager
from backend.model_cache import model_cache
from backend.schemas import CitizenReportCreate, CitizenReportVerifyRequest
from backend.ws_events import live_broadcaster

router = APIRouter(prefix="/citizen-reports", tags=["Citizen Science & Crowd-Sourced Observations"])

_WGS84_TO_UTM46N = Transformer.from_crs("EPSG:4326", "EPSG:32646", always_xy=True)
DEDUP_RADIUS_M = 500.0
DEDUP_WINDOW_SECONDS = 2 * 3600.0
VALID_OBSERVATION_TYPES = {
    "tension_crack",
    "slope_subsidence",
    "rockfall",
    "mud_discharge",
    "retaining_wall_tilt",
}


class CitizenReportLifecycleStore:
    """Thread-safe SQLite store for citizen-report deduplication, lifecycle & audit trail."""

    def __init__(self, db_path: str | Path = "data/citizen_reports_lifecycle.db"):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS citizen_reports_meta (
                    report_id TEXT PRIMARY KEY,
                    canonical_report_id TEXT NOT NULL,
                    reporter_key TEXT NOT NULL,
                    observation_type TEXT NOT NULL,
                    latitude REAL NOT NULL,
                    longitude REAL NOT NULL,
                    utm_x REAL NOT NULL,
                    utm_y REAL NOT NULL,
                    status TEXT NOT NULL,
                    corroboration_count INTEGER NOT NULL DEFAULT 1,
                    segment_id TEXT,
                    corridor_id TEXT,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS verification_audit_log (
                    audit_id TEXT PRIMARY KEY,
                    report_id TEXT NOT NULL,
                    canonical_report_id TEXT NOT NULL,
                    segment_id TEXT,
                    action TEXT NOT NULL,
                    previous_status TEXT NOT NULL,
                    new_status TEXT NOT NULL,
                    actor_id TEXT NOT NULL,
                    notes TEXT,
                    alert_transition_id TEXT,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_cr_time ON citizen_reports_meta(created_at);
                CREATE INDEX IF NOT EXISTS idx_cr_canonical ON citizen_reports_meta(canonical_report_id);
                """
            )

    def register_and_deduplicate(
        self,
        report_id: str,
        reporter_key: str,
        observation_type: str,
        latitude: float,
        longitude: float,
        created_at: datetime,
        segment_id: Optional[str] = None,
        corridor_id: Optional[str] = None,
        radius_m: float = DEDUP_RADIUS_M,
        window_seconds: float = DEDUP_WINDOW_SECONDS,
    ) -> Dict[str, Any]:
        utm_x, utm_y = _WGS84_TO_UTM46N.transform(longitude, latitude)
        ts_iso = created_at.astimezone(timezone.utc).isoformat()
        win_start_iso = (created_at.astimezone(timezone.utc) - timedelta(seconds=window_seconds)).isoformat()

        with self._lock, self._connect() as conn:
            candidates = conn.execute(
                """
                SELECT * FROM citizen_reports_meta
                WHERE observation_type = ? AND created_at >= ? AND created_at <= ?
                  AND report_id = canonical_report_id
                ORDER BY created_at ASC
                """,
                (observation_type, win_start_iso, ts_iso),
            ).fetchall()

            matched_canonical = None
            min_dist_m = None
            for cand in candidates:
                dist = ((utm_x - float(cand["utm_x"])) ** 2 + (utm_y - float(cand["utm_y"])) ** 2) ** 0.5
                if dist <= radius_m:
                    matched_canonical = cand
                    min_dist_m = dist
                    break

            if matched_canonical is not None:
                canon_id = str(matched_canonical["report_id"])
                # Same-source duplicate policy: only independent reporters increment corroboration
                existing_same_source = conn.execute(
                    """
                    SELECT 1 FROM citizen_reports_meta
                    WHERE canonical_report_id = ? AND reporter_key = ?
                    """,
                    (canon_id, reporter_key),
                ).fetchone()
                if existing_same_source is None:
                    conn.execute(
                        "UPDATE citizen_reports_meta SET corroboration_count = corroboration_count + 1 WHERE report_id = ?",
                        (canon_id,),
                    )
                updated_canon = conn.execute(
                    "SELECT corroboration_count FROM citizen_reports_meta WHERE report_id = ?", (canon_id,)
                ).fetchone()
                corr_cnt = int(updated_canon["corroboration_count"]) if updated_canon else 1
                rep_status = "DUPLICATE_LINKED"
            else:
                canon_id = report_id
                corr_cnt = 1
                rep_status = "PENDING_VERIFICATION" if observation_type in {"tension_crack", "rockfall"} else "SUBMITTED"

            conn.execute(
                """
                INSERT INTO citizen_reports_meta
                (report_id, canonical_report_id, reporter_key, observation_type, latitude, longitude,
                 utm_x, utm_y, status, corroboration_count, segment_id, corridor_id, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    report_id,
                    canon_id,
                    reporter_key,
                    observation_type,
                    latitude,
                    longitude,
                    utm_x,
                    utm_y,
                    rep_status,
                    corr_cnt,
                    segment_id,
                    corridor_id,
                    ts_iso,
                ),
            )
            return {
                "report_id": report_id,
                "canonical_report_id": canon_id,
                "lifecycle_status": rep_status,
                "corroboration_count": corr_cnt,
                "dedup_distance_m": round(min_dist_m, 2) if min_dist_m is not None else None,
            }

    def get_report(self, report_id: str) -> Optional[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM citizen_reports_meta WHERE report_id = ?", (report_id,)
            ).fetchone()
            return dict(row) if row else None

    def get_audit_trail(self, report_id: str) -> List[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM verification_audit_log WHERE report_id = ? ORDER BY created_at ASC",
                (report_id,),
            ).fetchall()
            return [dict(r) for r in rows]

    def verify_or_dismiss(
        self,
        report_id: str,
        action: str,
        actor_id: str,
        notes: Optional[str],
        segment_id: Optional[str],
        state_machine: AlertStateMachine,
    ) -> Dict[str, Any]:
        now_iso = datetime.now(timezone.utc).isoformat()
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM citizen_reports_meta WHERE report_id = ?", (report_id,)
            ).fetchone()
            if row is None:
                return {"found": False}

            prev_status = str(row["status"])
            canon_id = str(row["canonical_report_id"])
            resolved_seg = segment_id or row["segment_id"] or "NH37-IMPHAL-JIRIBAM-SEG-00001"
            resolved_corr = row["corridor_id"] or (
                model_cache.segment_lookup.get(resolved_seg, {}).get("corridor_id", "NH37-IMPHAL-JIRIBAM")
            )

            if action == "verify":
                if prev_status == "DISMISSED":
                    return {"conflict": "Cannot verify a report that has already been dismissed."}
                if prev_status == "VERIFIED":
                    return {
                        "found": True,
                        "idempotent_replay": True,
                        "report_id": report_id,
                        "canonical_report_id": canon_id,
                        "previous_status": prev_status,
                        "new_status": "VERIFIED",
                        "actor_id": actor_id,
                        "alert_state": (state_machine.get_segment_state(resolved_seg) or {}).get("current_state", "RED"),
                        "alert_transition_id": None,
                    }
                new_status = "VERIFIED"
                sm_out = state_machine.evaluate_window(
                    AlertEvaluationInput(
                        segment_id=resolved_seg,
                        corridor_id=resolved_corr,
                        window_id=f"ENG_VERIFY_{report_id}",
                        observation_timestamp=datetime.now(timezone.utc),
                        model_version=model_cache.model_version,
                        calibrated_probability=None,
                        weather_status="ENGINEER_OVERRIDE",
                        engineer_confirmed_report_id=canon_id,
                        engineer_actor_id=actor_id,
                    )
                )
            else:
                if prev_status == "DISMISSED":
                    return {
                        "found": True,
                        "idempotent_replay": True,
                        "report_id": report_id,
                        "canonical_report_id": canon_id,
                        "previous_status": prev_status,
                        "new_status": "DISMISSED",
                        "actor_id": actor_id,
                        "alert_state": (state_machine.get_segment_state(resolved_seg) or {}).get("current_state", "GREEN"),
                        "alert_transition_id": None,
                    }
                new_status = "DISMISSED"
                sm_out = state_machine.resolve_amber_dismissal(
                    segment_id=resolved_seg,
                    corridor_id=resolved_corr,
                    report_id=canon_id,
                    actor_id=actor_id,
                    dismiss_reason=notes or "Dismissed by field engineer",
                )

            conn.execute(
                "UPDATE citizen_reports_meta SET status = ?, segment_id = ? WHERE report_id = ?",
                (new_status, resolved_seg, report_id),
            )
            audit_id = str(uuid.uuid4())
            conn.execute(
                """
                INSERT INTO verification_audit_log
                (audit_id, report_id, canonical_report_id, segment_id, action, previous_status,
                 new_status, actor_id, notes, alert_transition_id, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    audit_id,
                    report_id,
                    canon_id,
                    resolved_seg,
                    action,
                    prev_status,
                    new_status,
                    actor_id,
                    notes,
                    sm_out.get("transition_id"),
                    now_iso,
                ),
            )
            return {
                "found": True,
                "idempotent_replay": False,
                "audit_id": audit_id,
                "report_id": report_id,
                "canonical_report_id": canon_id,
                "segment_id": resolved_seg,
                "previous_status": prev_status,
                "new_status": new_status,
                "actor_id": actor_id,
                "alert_state": sm_out.get("alert_state"),
                "alert_transition_id": sm_out.get("transition_id"),
                "timestamp": now_iso,
            }


report_lifecycle_store = CitizenReportLifecycleStore()


def _parse_engineer_tokens() -> Dict[str, str]:
    raw = os.getenv("ENGINEER_AUTH_TOKENS", "drishti-eng-token-01:field_engineer_01,drishti-admin-token-01:admin_01")
    mapping: Dict[str, str] = {}
    for pair in raw.split(","):
        if ":" in pair:
            tok, actor = pair.split(":", 1)
            mapping[tok.strip()] = actor.strip()
    return mapping


def require_field_engineer(
    x_engineer_token: Optional[str] = Header(default=None, alias="X-Engineer-Token"),
    authorization: Optional[str] = Header(default=None, alias="Authorization"),
) -> str:
    """
    Server-side authorization dependency for field-engineer actions.
    Never trusts client-supplied role or actor_id fields.
    """
    token = x_engineer_token
    if not token and authorization and authorization.lower().startswith("bearer "):
        token = authorization[7:].strip()
    if not token:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Missing field-engineer credentials.")
    tokens = _parse_engineer_tokens()
    actor_id = tokens.get(token)
    if not actor_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Unauthorized field-engineer token.")
    return actor_id


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    summary="Ingest Geo-Tagged Citizen Crack / Slope Photo",
    description="Stores citizen ground observations with EPSG:32646 500m/2h deduplication."
)
async def submit_citizen_report(report: CitizenReportCreate):
    if report.observation_type not in VALID_OBSERVATION_TYPES:
        raise HTTPException(
            status_code=422,
            detail=f"Unsupported observation_type '{report.observation_type}'. Allowed: {sorted(VALID_OBSERVATION_TYPES)}",
        )

    report_id = str(uuid.uuid4())
    now_utc = datetime.now(timezone.utc)
    timestamp_str = now_utc.isoformat()

    photo_url = None
    if report.photo_base64:
        try:
            raw_b64 = report.photo_base64.split(",", 1)[1] if "," in report.photo_base64 else report.photo_base64
            img_bytes = base64.b64decode(raw_b64)
            filename = f"crack_{report_id[:8]}.jpg"
            file_path = os.path.join(settings.UPLOAD_DIR, filename)
            with open(file_path, "wb") as f:
                f.write(img_bytes)
            photo_url = f"/uploads/citizen_photos/{filename}"
        except Exception as e:
            print("[Photo Save Warning]", e)

    reporter_key = (report.phone_number or report.reporter_name).strip().lower()
    dedup = report_lifecycle_store.register_and_deduplicate(
        report_id=report_id,
        reporter_key=reporter_key,
        observation_type=report.observation_type,
        latitude=report.latitude,
        longitude=report.longitude,
        created_at=now_utc,
    )

    doc = {
        "_id": report_id,
        "reporter_name": report.reporter_name,
        "phone_number": report.phone_number,
        "location": {
            "type": "Point",
            "coordinates": [report.longitude, report.latitude],
        },
        "latitude": report.latitude,
        "longitude": report.longitude,
        "elevation_m": report.elevation_m,
        "district": report.district or "Unspecified",
        "state": report.state or "India",
        "observation_type": report.observation_type,
        "crack_width_cm": report.crack_width_cm,
        "crack_length_m": report.crack_length_m,
        "movement_speed": report.movement_speed,
        "hazard_level": report.hazard_level,
        "notes": report.notes,
        "photo_url": photo_url,
        "timestamp": timestamp_str,
        "canonical_report_id": dedup["canonical_report_id"],
        "lifecycle_status": dedup["lifecycle_status"],
        "corroboration_count": dedup["corroboration_count"],
    }

    inserted_id = await db_manager.insert_citizen_report(doc)
    # Keep MongoDB-returned ID aligned if DB was connected, else report_id matches
    res_payload = {
        "status": "INGESTED",
        "report_id": report_id if not db_manager.is_connected else inserted_id,
        "canonical_report_id": dedup["canonical_report_id"],
        "lifecycle_status": dedup["lifecycle_status"],
        "corroboration_count": dedup["corroboration_count"],
        "dedup_distance_m": dedup["dedup_distance_m"],
        "message": "Citizen geotechnical observation stored successfully.",
        "location": {
            "latitude": report.latitude,
            "longitude": report.longitude,
            "coordinates_geojson": [report.longitude, report.latitude],
        },
        "observation_type": report.observation_type,
        "hazard_level": report.hazard_level,
        "photo_url": photo_url,
    }
    await live_broadcaster.broadcast("citizen_report_created", res_payload)
    return res_payload


@router.post(
    "/{report_id}/verify",
    summary="Authorized Field-Engineer Verification or Dismissal",
    description="Promotes AMBER->RED on verify or dismisses report with full audit trail."
)
async def verify_citizen_report(
    report_id: str,
    body: CitizenReportVerifyRequest,
    actor_id: str = Depends(require_field_engineer),
):
    res = report_lifecycle_store.verify_or_dismiss(
        report_id=report_id,
        action=body.action,
        actor_id=actor_id,
        notes=body.notes,
        segment_id=body.segment_id,
        state_machine=alert_state_machine,
    )
    if res.get("conflict"):
        raise HTTPException(status_code=409, detail=res["conflict"])
    if not res.get("found"):
        raise HTTPException(status_code=404, detail=f"Citizen report {report_id} not found.")
    await live_broadcaster.broadcast("citizen_report_verified", res)
    return res


@router.get(
    "/live",
    summary="List Persisted Live Citizen Reports",
    description="Returns persisted citizen reports from the lifecycle SQLite/MongoDB store with no mock fallbacks."
)
async def get_live_citizen_reports(limit: int = Query(100, ge=1, le=500)):
    with report_lifecycle_store._lock, report_lifecycle_store._connect() as conn:
        rows = conn.execute(
            """
            SELECT report_id, canonical_report_id, observation_type, latitude, longitude,
                   status, corroboration_count, segment_id, corridor_id, created_at
            FROM citizen_reports_meta
            ORDER BY created_at DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
    reports = [dict(r) for r in rows]
    return {
        "count": len(reports),
        "storage_backend": "MongoDB+SQLite" if db_manager.is_connected else "SQLite",
        "reports": reports,
    }


@router.get(
    "/nearby",
    summary="Query Nearby Geo-Tagged Citizen Reports (2dsphere Index)",
    description="Uses MongoDB $near geospatial query to find ground cracks and slope movement within a radius of target coordinates."
)
async def get_nearby_citizen_reports(
    lat: float = Query(..., ge=6.5, le=38.5, description="Search center latitude"),
    lon: float = Query(..., ge=66.5, le=100.0, description="Search center longitude"),
    radius_km: float = Query(15.0, ge=0.5, le=100.0, description="Search radius in kilometers"),
    limit: int = Query(25, ge=1, le=100, description="Maximum reports to return"),
):
    reports = await db_manager.query_nearby_reports(
        lat=lat,
        lon=lon,
        radius_km=radius_km,
        limit=limit,
    )
    return {
        "search_center": {"latitude": lat, "longitude": lon},
        "radius_km": radius_km,
        "count": len(reports),
        "reports": reports,
    }


@router.get(
    "/stats",
    summary="Citizen Report Statistical Summary",
    description="Aggregates reported hazard types and severity distribution across the database."
)
async def get_report_stats():
    all_reports = await db_manager.query_nearby_reports(lat=20.0, lon=78.0, radius_km=3000.0, limit=1000)
    types_count: Dict[str, int] = {}
    severity_count: Dict[str, int] = {}
    for r in all_reports:
        t = r.get("observation_type", "other")
        types_count[t] = types_count.get(t, 0) + 1
        s = r.get("hazard_level", "UNKNOWN")
        severity_count[s] = severity_count.get(s, 0) + 1

    return {
        "total_verified_citizen_reports": len(all_reports),
        "breakdown_by_observation_type": types_count,
        "breakdown_by_hazard_level": severity_count,
    }
