from __future__ import annotations

from fastapi import APIRouter, Query

from backend.live_weather_poller import live_weather_poller
from backend.weather_provenance import LiveWeatherResponse, LiveWeatherStatusResponse

router = APIRouter(prefix="/weather", tags=["Live Weather Provenance & QC"])


@router.get("/live", response_model=LiveWeatherResponse)
async def get_live_weather(refresh: bool = Query(default=False)):
    if refresh:
        return await live_weather_poller.poll_once(force=True)
    cached = live_weather_poller.get_latest_weather()
    if cached is not None:
        return cached
    return await live_weather_poller.poll_once(force=True)


@router.get("/status", response_model=LiveWeatherStatusResponse)
async def get_weather_status():
    return live_weather_poller.get_source_status()
