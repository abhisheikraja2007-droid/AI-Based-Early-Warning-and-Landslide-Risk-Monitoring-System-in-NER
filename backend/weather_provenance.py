from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field


class WeatherProvenance(str, Enum):
    IMD_AWS = "IMD_AWS"
    GPM_IMERG = "GPM_IMERG"
    MODEL_DERIVED_DATA = "MODEL_DERIVED_DATA"
    UNAVAILABLE = "UNAVAILABLE"


class WeatherSourceHealth(BaseModel):
    source_id: str
    provenance: WeatherProvenance
    status: str
    freshness_minutes: Optional[float] = None
    last_success_utc: Optional[str] = None
    last_attempt_utc: Optional[str] = None
    error_message: Optional[str] = None
    station_or_grid_count: int = 0


class CorridorWeatherSummary(BaseModel):
    corridor_id: str
    anchor_lat: float
    anchor_lon: float
    observation_time_utc: str
    rain_1h_mm: Optional[float] = None
    rain_3h_mm: Optional[float] = None
    rain_24h_mm: Optional[float] = None
    api_7d_mm: Optional[float] = None
    api_30d_mm: Optional[float] = None
    soil_moisture_0_7cm: Optional[float] = None
    provenance: WeatherProvenance
    qc_status: str
    freshness_minutes: Optional[float] = None
    is_stale: bool = False


class LiveWeatherStatusResponse(BaseModel):
    active_provenance: WeatherProvenance
    is_live_operational: bool
    is_stale: bool
    poll_interval_seconds: int
    last_poll_utc: Optional[str] = None
    sources: List[WeatherSourceHealth] = Field(default_factory=list)


class LiveWeatherResponse(BaseModel):
    generated_at_utc: str
    active_provenance: WeatherProvenance
    is_stale: bool
    corridors: Dict[str, CorridorWeatherSummary] = Field(default_factory=dict)
    sources: List[WeatherSourceHealth] = Field(default_factory=list)


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()
