# DRISHTI-NER Phase 7 Live Operations Guide

## 1. Live Architecture Overview

DRISHTI-NER operates as a provenance-aware, continuously refreshed geospatial early-warning command center covering **1,878 100 m segments** across **NH-37 (Imphal–Jiribam, 890 segments)** and **NH-2 (Kohima–Imphal, 988 segments)**.

- **Weather Ingestion (`backend/live_weather_poller.py`)**:
  - Single-owner lease-protected SQLite scheduler (`data/live_weather.db`).
  - Source priority: `IMD_AWS` (if `IMD_AWS_ENDPOINT` configured) → `GPM_IMERG` (if `GPM_IMERG_ENDPOINT` configured) → `Open-Meteo` (`MODEL_DERIVED_DATA` via `https://api.open-meteo.com/v1/forecast`) → `UNAVAILABLE`.
  - Historical 2025 NetCDF (`data/rainfall/RF25_ind2025_rfp25.nc`) is strictly quarantined from live operational paths.
- **Corridor Snapshot Engine (`backend/corridors.py`)**:
  - Batch-evaluates all 1,878 segments using `LeanModelCache` (XGBoost Booster + Platt calibrator) and persisted `AlertStateMachine` overrides (`data/alert_state.db`).
  - Serves `GET /api/v1/corridors/live-geojson` (and `/live`) in `EPSG:4326` without mutating state per GET request.
- **Road-Graph Safe Routing (`backend/road_graph_router.py`)**:
  - Builds a `networkx` graph from `data/inventory/corridor_spatial_features.parquet` (`EPSG:32646`), excluding `RED` segments and penalizing `AMBER`/`YELLOW`.
  - Served at `GET /api/v1/routing/safe-path`.
- **Citizen Report Persistence (`backend/database.py`, `backend/routers/citizen_reports.py`)**:
  - Persisted exclusively in MongoDB or SQLite (`data/citizen_reports_store.db` & `data/citizen_reports_lifecycle.db`); `data/citizen_reports_fallback.json` is eliminated from production paths.
- **Real-Time Push (`backend/ws_events.py`, `backend/main.py`)**:
  - WebSocket `/ws/live-corridors` broadcasts `corridor_snapshot_updated`, `citizen_report_created`, `citizen_report_verified`, and `weather_source_status_changed` with sequence IDs and heartbeats.

## 2. Running Locally

```powershell
.venv\Scripts\python.exe -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
npm run dev
```

## 3. Verification Commands

```powershell
.venv\Scripts\python.exe -m pytest tests/ ml/spatial_unet/test_pipeline.py -v
npx tsc --noEmit
npm run build
```
