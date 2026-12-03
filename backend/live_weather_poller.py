from __future__ import annotations

import asyncio
import json
import logging
import os
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx
import numpy as np
from pyproj import Transformer

from backend.weather_provenance import (
    CorridorWeatherSummary,
    LiveWeatherResponse,
    LiveWeatherStatusResponse,
    WeatherProvenance,
    WeatherSourceHealth,
    utc_now_iso,
)
from ml.temporal_engine.weather_adapters import GPMIMERGEarlyAdapter, IMDAWSAdapter
from ml.temporal_engine.weather_qc import WeatherQCConfig

logger = logging.getLogger("drishti.weather_poller")

OPEN_METEO_URL = "https://api.open-meteo.com/v1/forecast"
DEFAULT_POLL_INTERVAL_SECONDS = int(os.getenv("WEATHER_POLL_INTERVAL_SECONDS", "300"))
STALE_THRESHOLD_MINUTES = float(os.getenv("WEATHER_STALE_MINUTES", "90.0"))
DB_PATH = Path(os.getenv("LIVE_WEATHER_DB_PATH", "data/live_weather.db"))


class OpenMeteoAdapter:
    SOURCE_ID = "OPEN_METEO_ECMWF"
    PROVENANCE = WeatherProvenance.MODEL_DERIVED_DATA

    @staticmethod
    def compute_from_hourly(
        hourly_times: List[str],
        hourly_precip: List[Optional[float]],
        hourly_soil_moisture: Optional[List[Optional[float]]],
        now_utc: Optional[datetime] = None,
    ) -> Dict[str, Any]:
        t_now = now_utc or datetime.now(timezone.utc)
        parsed: List[Tuple[datetime, float, Optional[float]]] = []
        for idx, ts_str in enumerate(hourly_times):
            dt = datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            if dt > t_now:
                continue
            p_val = hourly_precip[idx] if idx < len(hourly_precip) else None
            p = float(p_val) if p_val is not None and np.isfinite(p_val) and float(p_val) >= 0.0 else 0.0
            sm_val = (
                hourly_soil_moisture[idx]
                if hourly_soil_moisture and idx < len(hourly_soil_moisture)
                else None
            )
            sm = float(sm_val) if sm_val is not None and np.isfinite(sm_val) else None
            parsed.append((dt, p, sm))

        if not parsed:
            raise ValueError("No past/current hourly observations returned from Open-Meteo")

        latest_dt, _, latest_sm = parsed[-1]
        for _, _, sm in reversed(parsed):
            if sm is not None:
                latest_sm = sm
                break

        precip_vals = np.array([row[1] for row in parsed], dtype=np.float64)
        rain_1h = float(precip_vals[-1])
        rain_3h = float(np.sum(precip_vals[-3:]))
        rain_24h = float(np.sum(precip_vals[-24:]))

        daily_totals: List[float] = []
        n_hours = len(precip_vals)
        for day_idx in range(30):
            end_i = n_hours - day_idx * 24
            start_i = max(0, end_i - 24)
            if end_i <= 0:
                break
            daily_totals.append(float(np.sum(precip_vals[start_i:end_i])))

        api_7d = 0.0
        for k, d_mm in enumerate(daily_totals[:7]):
            api_7d += (0.85 ** (k + 1)) * d_mm

        api_30d = 0.0
        for k, d_mm in enumerate(daily_totals[:30]):
            api_30d += (0.92 ** (k + 1)) * d_mm

        freshness_min = max(0.0, (t_now - latest_dt).total_seconds() / 60.0)
        return {
            "observation_time_utc": latest_dt.isoformat(),
            "rain_1h_mm": round(rain_1h, 3),
            "rain_3h_mm": round(rain_3h, 3),
            "rain_24h_mm": round(rain_24h, 3),
            "api_7d_mm": round(api_7d, 3),
            "api_30d_mm": round(api_30d, 3),
            "soil_moisture_0_7cm": round(latest_sm, 4) if latest_sm is not None else None,
            "freshness_minutes": round(freshness_min, 2),
        }

    @classmethod
    async def fetch_anchor(
        cls,
        corridor_id: str,
        lat: float,
        lon: float,
        client: httpx.AsyncClient,
    ) -> CorridorWeatherSummary:
        params = {
            "latitude": f"{lat:.5f}",
            "longitude": f"{lon:.5f}",
            "hourly": "precipitation,soil_moisture_0_to_7cm",
            "past_days": 30,
            "forecast_days": 1,
            "timezone": "UTC",
        }
        resp = await client.get(OPEN_METEO_URL, params=params, timeout=15.0)
        resp.raise_for_status()
        payload = resp.json()
        hourly = payload.get("hourly") or {}
        metrics = cls.compute_from_hourly(
            hourly_times=hourly.get("time", []),
            hourly_precip=hourly.get("precipitation", []),
            hourly_soil_moisture=hourly.get("soil_moisture_0_to_7cm"),
        )
        freshness = float(metrics["freshness_minutes"])
        return CorridorWeatherSummary(
            corridor_id=corridor_id,
            anchor_lat=lat,
            anchor_lon=lon,
            observation_time_utc=metrics["observation_time_utc"],
            rain_1h_mm=metrics["rain_1h_mm"],
            rain_3h_mm=metrics["rain_3h_mm"],
            rain_24h_mm=metrics["rain_24h_mm"],
            api_7d_mm=metrics["api_7d_mm"],
            api_30d_mm=metrics["api_30d_mm"],
            soil_moisture_0_7cm=metrics["soil_moisture_0_7cm"],
            provenance=cls.PROVENANCE,
            qc_status="VALID" if freshness <= STALE_THRESHOLD_MINUTES else "STALE",
            freshness_minutes=freshness,
            is_stale=freshness > STALE_THRESHOLD_MINUTES,
        )


class LiveWeatherPoller:
    def __init__(self, db_path: Path = DB_PATH, poll_interval_seconds: int = DEFAULT_POLL_INTERVAL_SECONDS):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.poll_interval_seconds = poll_interval_seconds
        self.instance_id = f"{os.getpid()}-{uuid.uuid4().hex[:8]}"
        self._task: Optional[asyncio.Task[Any]] = None
        self._stop_event = asyncio.Event()
        self._on_status_change_cb: Optional[Any] = None
        self._last_provenance: Optional[WeatherProvenance] = None
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS weather_snapshots (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    generated_at_utc TEXT NOT NULL,
                    active_provenance TEXT NOT NULL,
                    is_stale INTEGER NOT NULL,
                    payload_json TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS weather_poll_lease (
                    lease_key TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL,
                    expires_at_epoch REAL NOT NULL
                )
                """
            )
            conn.commit()

    def _acquire_lease(self, lease_seconds: float = 120.0) -> bool:
        now_epoch = datetime.now(timezone.utc).timestamp()
        expires = now_epoch + lease_seconds
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT owner_id, expires_at_epoch FROM weather_poll_lease WHERE lease_key = 'global'"
            ).fetchone()
            if row is not None and row["owner_id"] != self.instance_id and float(row["expires_at_epoch"]) > now_epoch:
                conn.rollback()
                return False
            conn.execute(
                """
                INSERT INTO weather_poll_lease(lease_key, owner_id, expires_at_epoch)
                VALUES ('global', ?, ?)
                ON CONFLICT(lease_key) DO UPDATE SET owner_id = excluded.owner_id, expires_at_epoch = excluded.expires_at_epoch
                """,
                (self.instance_id, expires),
            )
            conn.commit()
            return True

    def _compute_corridor_anchors(self) -> Dict[str, Tuple[float, float]]:
        try:
            from backend.model_cache import model_cache

            if not model_cache.segment_lookup:
                model_cache.load_models(load_legacy_unet=False)
            transformer = Transformer.from_crs("EPSG:32646", "EPSG:4326", always_xy=True)
            grouped: Dict[str, List[Tuple[float, float]]] = {}
            for seg in model_cache.segment_lookup.values():
                cid = str(seg.get("corridor_id", "NH37-IMPHAL-JIRIBAM"))
                cx = float(seg.get("centroid_x", 0.0))
                cy = float(seg.get("centroid_y", 0.0))
                if cx > 0 and cy > 0:
                    grouped.setdefault(cid, []).append((cx, cy))
            anchors: Dict[str, Tuple[float, float]] = {}
            for cid, pts in grouped.items():
                arr = np.array(pts, dtype=np.float64)
                mx, my = float(np.mean(arr[:, 0])), float(np.mean(arr[:, 1]))
                lon, lat = transformer.transform(mx, my)
                anchors[cid] = (round(float(lat), 5), round(float(lon), 5))
            if anchors:
                return anchors
        except Exception as exc:
            logger.warning("Falling back to default corridor anchors: %s", exc)
        return {
            "NH37-IMPHAL-JIRIBAM": (24.7995, 93.4950),
            "NH2-KOHIMA-IMPHAL": (25.2580, 94.0410),
        }

    async def _try_imd_aws(self, client: httpx.AsyncClient, anchors: Dict[str, Tuple[float, float]]) -> Tuple[Optional[Dict[str, CorridorWeatherSummary]], WeatherSourceHealth]:
        endpoint = os.getenv("IMD_AWS_ENDPOINT", "").strip()
        attempt_ts = utc_now_iso()
        if not endpoint:
            return None, WeatherSourceHealth(
                source_id=IMDAWSAdapter.SOURCE_ID,
                provenance=WeatherProvenance.IMD_AWS,
                status="UNCONFIGURED",
                last_attempt_utc=attempt_ts,
                error_message="IMD_AWS_ENDPOINT not configured",
            )
        try:
            resp = await client.get(endpoint, timeout=10.0)
            resp.raise_for_status()
            records = resp.json()
            obs_list = IMDAWSAdapter.parse_records(records, qc_config=WeatherQCConfig())
            valid = [o for o in obs_list if o.qc_status == "VALID"]
            if not valid:
                raise ValueError("No QC-valid IMD AWS observations")
            summaries: Dict[str, CorridorWeatherSummary] = {}
            for cid, (lat, lon) in anchors.items():
                nearest = min(
                    valid,
                    key=lambda o: (o.spatial_coordinates[0] - lat) ** 2 + (o.spatial_coordinates[1] - lon) ** 2,
                )
                summaries[cid] = CorridorWeatherSummary(
                    corridor_id=cid,
                    anchor_lat=lat,
                    anchor_lon=lon,
                    observation_time_utc=nearest.timestamp.isoformat(),
                    rain_1h_mm=round(float(nearest.rainfall_mm), 3),
                    rain_3h_mm=round(float(nearest.rainfall_mm), 3),
                    rain_24h_mm=round(float(nearest.rainfall_mm), 3),
                    api_7d_mm=round(float(nearest.rainfall_mm), 3),
                    api_30d_mm=round(float(nearest.rainfall_mm), 3),
                    soil_moisture_0_7cm=None,
                    provenance=WeatherProvenance.IMD_AWS,
                    qc_status=nearest.qc_status,
                    freshness_minutes=round(float(nearest.data_age_minutes), 2),
                    is_stale=nearest.data_age_minutes > STALE_THRESHOLD_MINUTES,
                )
            max_age = max(o.data_age_minutes for o in valid)
            return summaries, WeatherSourceHealth(
                source_id=IMDAWSAdapter.SOURCE_ID,
                provenance=WeatherProvenance.IMD_AWS,
                status="ACTIVE",
                freshness_minutes=round(float(max_age), 2),
                last_success_utc=attempt_ts,
                last_attempt_utc=attempt_ts,
                station_or_grid_count=len(valid),
            )
        except Exception as exc:
            return None, WeatherSourceHealth(
                source_id=IMDAWSAdapter.SOURCE_ID,
                provenance=WeatherProvenance.IMD_AWS,
                status="UNAVAILABLE",
                last_attempt_utc=attempt_ts,
                error_message=str(exc),
            )

    async def _try_gpm_imerg(self, client: httpx.AsyncClient, anchors: Dict[str, Tuple[float, float]]) -> Tuple[Optional[Dict[str, CorridorWeatherSummary]], WeatherSourceHealth]:
        endpoint = os.getenv("GPM_IMERG_ENDPOINT", "").strip()
        attempt_ts = utc_now_iso()
        if not endpoint:
            return None, WeatherSourceHealth(
                source_id=GPMIMERGEarlyAdapter.SOURCE_ID,
                provenance=WeatherProvenance.GPM_IMERG,
                status="UNCONFIGURED",
                last_attempt_utc=attempt_ts,
                error_message="GPM_IMERG_ENDPOINT not configured",
            )
        try:
            resp = await client.get(endpoint, timeout=10.0)
            resp.raise_for_status()
            obs_list = GPMIMERGEarlyAdapter.parse_records(resp.json())
            valid = [o for o in obs_list if o.qc_status == "VALID"]
            if not valid:
                raise ValueError("No QC-valid GPM IMERG observations")
            summaries: Dict[str, CorridorWeatherSummary] = {}
            for cid, (lat, lon) in anchors.items():
                nearest = min(
                    valid,
                    key=lambda o: (o.spatial_coordinates[0] - lat) ** 2 + (o.spatial_coordinates[1] - lon) ** 2,
                )
                summaries[cid] = CorridorWeatherSummary(
                    corridor_id=cid,
                    anchor_lat=lat,
                    anchor_lon=lon,
                    observation_time_utc=nearest.timestamp.isoformat(),
                    rain_1h_mm=round(float(nearest.rainfall_mm) * 2.0, 3),
                    rain_3h_mm=round(float(nearest.rainfall_mm) * 2.0, 3),
                    rain_24h_mm=round(float(nearest.rainfall_mm) * 2.0, 3),
                    api_7d_mm=round(float(nearest.rainfall_mm) * 2.0, 3),
                    api_30d_mm=round(float(nearest.rainfall_mm) * 2.0, 3),
                    soil_moisture_0_7cm=None,
                    provenance=WeatherProvenance.GPM_IMERG,
                    qc_status=nearest.qc_status,
                    freshness_minutes=round(float(nearest.data_age_minutes), 2),
                    is_stale=nearest.data_age_minutes > 240.0,
                )
            max_age = max(o.data_age_minutes for o in valid)
            return summaries, WeatherSourceHealth(
                source_id=GPMIMERGEarlyAdapter.SOURCE_ID,
                provenance=WeatherProvenance.GPM_IMERG,
                status="ACTIVE",
                freshness_minutes=round(float(max_age), 2),
                last_success_utc=attempt_ts,
                last_attempt_utc=attempt_ts,
                station_or_grid_count=len(valid),
            )
        except Exception as exc:
            return None, WeatherSourceHealth(
                source_id=GPMIMERGEarlyAdapter.SOURCE_ID,
                provenance=WeatherProvenance.GPM_IMERG,
                status="UNAVAILABLE",
                last_attempt_utc=attempt_ts,
                error_message=str(exc),
            )

    async def _try_open_meteo(self, client: httpx.AsyncClient, anchors: Dict[str, Tuple[float, float]]) -> Tuple[Optional[Dict[str, CorridorWeatherSummary]], WeatherSourceHealth]:
        attempt_ts = utc_now_iso()
        try:
            corridor_results: Dict[str, CorridorWeatherSummary] = {}
            for cid, (lat, lon) in anchors.items():
                corridor_results[cid] = await OpenMeteoAdapter.fetch_anchor(cid, lat, lon, client)
            max_freshness = max(
                (c.freshness_minutes for c in corridor_results.values() if c.freshness_minutes is not None),
                default=0.0,
            )
            return corridor_results, WeatherSourceHealth(
                source_id=OpenMeteoAdapter.SOURCE_ID,
                provenance=WeatherProvenance.MODEL_DERIVED_DATA,
                status="ACTIVE",
                freshness_minutes=max_freshness,
                last_success_utc=attempt_ts,
                last_attempt_utc=attempt_ts,
                station_or_grid_count=len(corridor_results),
            )
        except Exception as exc:
            return None, WeatherSourceHealth(
                source_id=OpenMeteoAdapter.SOURCE_ID,
                provenance=WeatherProvenance.MODEL_DERIVED_DATA,
                status="UNAVAILABLE",
                last_attempt_utc=attempt_ts,
                error_message=str(exc),
            )

    async def poll_once(self, force: bool = False) -> LiveWeatherResponse:
        if not force and not self._acquire_lease():
            cached = self.get_latest_weather()
            if cached is not None:
                return cached

        anchors = self._compute_corridor_anchors()
        async with httpx.AsyncClient() as client:
            imd_data, imd_health = await self._try_imd_aws(client, anchors)
            gpm_data, gpm_health = await self._try_gpm_imerg(client, anchors)
            om_data, om_health = await self._try_open_meteo(client, anchors)

        sources = [imd_health, gpm_health, om_health]
        if imd_data:
            active_prov = WeatherProvenance.IMD_AWS
            corridors = imd_data
        elif gpm_data:
            active_prov = WeatherProvenance.GPM_IMERG
            corridors = gpm_data
        elif om_data:
            active_prov = WeatherProvenance.MODEL_DERIVED_DATA
            corridors = om_data
        else:
            active_prov = WeatherProvenance.UNAVAILABLE
            corridors = {
                cid: CorridorWeatherSummary(
                    corridor_id=cid,
                    anchor_lat=lat,
                    anchor_lon=lon,
                    observation_time_utc=utc_now_iso(),
                    provenance=WeatherProvenance.UNAVAILABLE,
                    qc_status="UNAVAILABLE",
                    is_stale=True,
                )
                for cid, (lat, lon) in anchors.items()
            }

        is_stale = active_prov == WeatherProvenance.UNAVAILABLE or any(c.is_stale for c in corridors.values())
        snapshot = LiveWeatherResponse(
            generated_at_utc=utc_now_iso(),
            active_provenance=active_prov,
            is_stale=is_stale,
            corridors=corridors,
            sources=sources,
        )
        self._save_snapshot(snapshot)

        if self._last_provenance != active_prov:
            self._last_provenance = active_prov
            if self._on_status_change_cb is not None:
                try:
                    await self._on_status_change_cb(snapshot)
                except Exception:
                    pass

        return snapshot

    def _save_snapshot(self, snapshot: LiveWeatherResponse) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO weather_snapshots(generated_at_utc, active_provenance, is_stale, payload_json)
                VALUES (?, ?, ?, ?)
                """,
                (
                    snapshot.generated_at_utc,
                    snapshot.active_provenance.value,
                    1 if snapshot.is_stale else 0,
                    snapshot.model_dump_json(),
                ),
            )
            conn.execute(
                "DELETE FROM weather_snapshots WHERE id NOT IN (SELECT id FROM weather_snapshots ORDER BY id DESC LIMIT 100)"
            )
            conn.commit()

    def get_latest_weather(self) -> Optional[LiveWeatherResponse]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT payload_json FROM weather_snapshots ORDER BY id DESC LIMIT 1"
            ).fetchone()
        if row is None:
            return None
        return LiveWeatherResponse.model_validate_json(row["payload_json"])

    def get_source_status(self) -> LiveWeatherStatusResponse:
        latest = self.get_latest_weather()
        if latest is None:
            return LiveWeatherStatusResponse(
                active_provenance=WeatherProvenance.UNAVAILABLE,
                is_live_operational=False,
                is_stale=True,
                poll_interval_seconds=self.poll_interval_seconds,
                last_poll_utc=None,
                sources=[],
            )
        return LiveWeatherStatusResponse(
            active_provenance=latest.active_provenance,
            is_live_operational=latest.active_provenance != WeatherProvenance.UNAVAILABLE,
            is_stale=latest.is_stale,
            poll_interval_seconds=self.poll_interval_seconds,
            last_poll_utc=latest.generated_at_utc,
            sources=latest.sources,
        )

    def start_background_loop(self, on_status_change: Optional[Any] = None, on_polled: Optional[Any] = None) -> None:
        self._on_status_change_cb = on_status_change
        if self._task is not None and not self._task.done():
            return
        self._stop_event.clear()

        async def _runner() -> None:
            while not self._stop_event.is_set():
                try:
                    snap = await self.poll_once()
                    if on_polled is not None:
                        await on_polled(snap)
                except Exception as exc:
                    logger.error("Weather poll loop error: %s", exc)
                try:
                    await asyncio.wait_for(self._stop_event.wait(), timeout=self.poll_interval_seconds)
                except asyncio.TimeoutError:
                    continue

        self._task = asyncio.create_task(_runner())

    async def stop_background_loop(self) -> None:
        self._stop_event.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None


live_weather_poller = LiveWeatherPoller()
