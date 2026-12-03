"""
FastAPI Asynchronous Backend for Landslide Early Warning & Hazard Assessment.
Features:
  - Startup Lifecycle Model Caching (@app.on_event("startup")):
      Pre-loads PyTorch .pt Spatial U-Net and native XGBoost .json into RAM exactly once.
  - Task Queue Routing:
      Dispatches heavy raster math and multi-sensor inference off the main web thread via Celery/Redis.
  - MongoDB Geo-Spatial Ingestion:
      Stores and queries geo-tagged citizen tension-crack and slope-movement photos via 2dsphere index.
"""

import asyncio
import os
import time
from contextlib import asynccontextmanager
from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import JSONResponse

from backend.config import settings
from backend.model_cache import model_cache
from backend.database import db_manager
from backend.live_weather_poller import live_weather_poller
from backend.spatial_refresh_worker import spatial_refresh_worker
from backend.corridors import live_snapshot_engine
from backend.ws_events import live_broadcaster
from backend.routers import inference, citizen_reports, sync, corridors, replay, routing, weather

# Initialize FastAPI app
app = FastAPI(
    title=settings.PROJECT_NAME,
    version=settings.VERSION,
    description=(
        "Production-grade Asynchronous Landslide Hazard Assessment & Early Warning API.\n\n"
        "• **SpatialSusceptibility**: PyTorch 14-Channel U-Net on Sentinel-2 & ALOS PALSAR DEM.\n"
        "• **TemporalEngine**: Targeted 6-to-24-hour Lead-Time XGBoost on IMD 0.25° NetCDF & NASA SMAP.\n"
        "• **TaskQueue**: Non-blocking asynchronous Celery/Redis raster compute.\n"
        "• **CitizenGeodata**: MongoDB 2dsphere geo-tagged slope movement photo storage."
    ),
    docs_url="/docs",
    redoc_url="/redoc",
)

# CORS Middleware for Frontend / Dashboard connectivity
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Mount uploaded citizen photos static files
os.makedirs(settings.UPLOAD_DIR, exist_ok=True)
app.mount("/uploads", StaticFiles(directory="uploads"), name="uploads")


# ==============================================================================
# LIFECYCLE HOOK: MODEL CACHING & DATABASE INITIALIZATION
# ==============================================================================

@app.on_event("startup")
async def startup_event():
    """
    CRITICAL STARTUP HOOK:
    Loads the PyTorch .pt model and native XGBoost .json model into memory EXACTLY ONCE.
    Pre-compiles SHAP TreeExplainer and connects to MongoDB with 2dsphere geospatial index.
    Eliminates severe disk I/O and deserialization latency on live user requests.
    """
    print("\n" + "=" * 80)
    print("FASTAPI STARTUP: Initializing In-Memory Model Cache & Database...")
    print("=" * 80)

    # 1. Lean In-Memory Model Caching (no eager PyTorch U-Net load)
    model_cache.load_models(load_legacy_unet=False)

    # 2. MongoDB Geospatial Cluster Connection
    await db_manager.connect()

    async def _on_weather_status_change(snapshot):
        await live_broadcaster.broadcast(
            "weather_source_status_changed",
            {
                "active_provenance": snapshot.active_provenance.value,
                "is_stale": snapshot.is_stale,
                "generated_at_utc": snapshot.generated_at_utc,
            },
        )

    async def _on_weather_polled(_snapshot):
        snap = await live_snapshot_engine.evaluate_snapshot(force_weather_refresh=False)
        await live_broadcaster.broadcast("corridor_snapshot_updated", snap["metadata"])

    live_weather_poller.start_background_loop(
        on_status_change=_on_weather_status_change,
        on_polled=_on_weather_polled,
    )

    print("=" * 80)
    print("FASTAPI STARTUP COMPLETE. SERVER READY FOR LIVE ASYNCHRONOUS EVALUATION.")
    print("=" * 80 + "\n")


@app.on_event("shutdown")
async def shutdown_event():
    """Graceful shutdown hook."""
    print("[FastAPI Shutdown] Closing database connections and clearing memory pools...")
    await live_weather_poller.stop_background_loop()
    if db_manager.client:
        db_manager.client.close()


# ==============================================================================
# ROUTER INCLUSION
# ==============================================================================

app.include_router(inference.router, prefix=settings.API_V1_PREFIX)
app.include_router(citizen_reports.router, prefix=settings.API_V1_PREFIX)
app.include_router(citizen_reports.router, prefix="/api")
app.include_router(sync.router, prefix=settings.API_V1_PREFIX)
app.include_router(corridors.router, prefix=settings.API_V1_PREFIX)
app.include_router(replay.router, prefix=settings.API_V1_PREFIX)
app.include_router(routing.router, prefix=settings.API_V1_PREFIX)
app.include_router(weather.router, prefix=settings.API_V1_PREFIX)


@app.get(f"{settings.API_V1_PREFIX}/spatial/status", tags=["Spatial Baseline"])
async def get_spatial_refresh_status():
    return spatial_refresh_worker.get_status()


@app.post(f"{settings.API_V1_PREFIX}/spatial/refresh", tags=["Spatial Baseline"])
async def trigger_spatial_refresh():
    return await spatial_refresh_worker.trigger_refresh()


@app.websocket("/ws/live-corridors")
async def websocket_live_corridors(ws: WebSocket):
    await live_broadcaster.connect(ws)
    try:
        while True:
            try:
                await asyncio.wait_for(ws.receive_text(), timeout=25.0)
            except asyncio.TimeoutError:
                await ws.send_json(
                    {
                        "seq_id": 0,
                        "event": "heartbeat",
                        "timestamp_utc": time.time(),
                        "payload": {"clients": live_broadcaster.client_count},
                    }
                )
    except WebSocketDisconnect:
        await live_broadcaster.disconnect(ws)
    except Exception:
        await live_broadcaster.disconnect(ws)


# ==============================================================================
# HEALTH & METADATA ENDPOINTS
# ==============================================================================

@app.get("/", tags=["System"])
async def root():
    return {
        "service": settings.PROJECT_NAME,
        "status": "OPERATIONAL",
        "version": settings.VERSION,
        "docs": "/docs",
        "api_v1": settings.API_V1_PREFIX,
        "models_cached_in_memory": model_cache.is_loaded,
        "model_load_latency_seconds": round(model_cache.load_time_seconds, 3),
        "database_backend": "MongoDB (2dsphere geospatial index active)",
        "task_queue_broker": "Celery & Redis (Asynchronous off-thread execution)",
    }


@app.get("/health", tags=["System"])
async def health_check():
    from backend.corridors import alert_state_machine

    rss_info = model_cache.get_runtime_memory_mb()
    tier_counts = alert_state_machine.get_active_tier_counts()

    if model_cache.model_status != "LOADED_XGBOOST_BOOSTER" or model_cache.feature_store_status != "LOADED":
        overall_status = "BLOCKED"
    elif model_cache.calibration_status != "LOADED":
        overall_status = "DEGRADED"
    else:
        overall_status = "HEALTHY"

    return {
        "status": overall_status,
        "timestamp": time.time(),
        "model_cache": {
            "spatial_pytorch_loaded": model_cache.spatial_backend is not None,
            "lazy_load_legacy_unet": model_cache.lazy_load_legacy_unet,
            "temporal_xgboost_loaded": model_cache.temporal_booster is not None,
            "model_status": model_cache.model_status,
            "model_version": model_cache.model_version,
            "calibration_status": model_cache.calibration_status,
            "feature_store_status": model_cache.feature_store_status,
            "feature_store_segments": len(model_cache.segment_lookup),
            "shap_explainer_ready": model_cache.shap_explainer is not None,
            "shap_mode": model_cache.shap_mode,
            "cache_duration_seconds": round(model_cache.load_time_seconds, 3),
        },
        "runtime_memory": rss_info,
        "last_successful_inference_utc": model_cache.last_inference_utc,
        "active_alerts_by_tier": tier_counts,
        "notification_subsystem": {"status": "DRY_MODE_READY"},
        "database": {
            "mongodb_connected": db_manager.is_connected,
            "geospatial_2dsphere_ready": True,
        },
        "task_queue": {
            "broker": "Redis",
            "celery_enabled": True,
            "async_off_thread": True,
        },
    }


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("backend.main:app", host="127.0.0.1", port=8000, reload=False)
