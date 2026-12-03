# DRISHTI-NER — AI-Based Early Warning & Landslide Risk Monitoring System in NER

![Python](https://img.shields.io/badge/Python-3.11%2B-blue?style=for-the-badge&logo=python)
![FastAPI](https://img.shields.io/badge/FastAPI-0.110%2B-009688?style=for-the-badge&logo=fastapi)
![XGBoost](https://img.shields.io/badge/XGBoost-Monotonic_Booster-FF6600?style=for-the-badge)
![PyTorch](https://img.shields.io/badge/PyTorch-Spatial_U--Net-EE4C2C?style=for-the-badge&logo=pytorch)
![React](https://img.shields.io/badge/React-19-61DAFB?style=for-the-badge&logo=react)
![TypeScript](https://img.shields.io/badge/TypeScript-Strict-3178C6?style=for-the-badge&logo=typescript)

**DRISHTI-NER** is a production geospatial machine learning and operational early-warning platform engineered for landslide susceptibility modeling, hydrometeorological nowcasting, and hazard-aware emergency routing across **1,878 100 m road-corridor segments** in Northeast India:
- **NH-37 (Imphal–Jiribam):** 890 segments
- **NH-2 (Kohima–Imphal):** 988 segments

---

## Machine Learning Architecture & Scientific Pipeline

### 1. Hydrologically Conditioned Spatial Baseline & Upslope Wedges (Phase 1)
- **Metric CRS & DEM Conditioning (`ml/spatial_unet/dem_conditioning.py`)**: Reprojects Copernicus GLO-30 DEM (`COPERNICUS/DEM/GLO30`) into metric **UTM Zone 46N (`EPSG:32646`)** and applies selective least-cost depression breaching (`WhiteboxTools.breach_depressions_least_cost`) to eliminate road-bench DEM artifacts while preserving natural drainage networks.
- **Geomorphometric Derivatives & Reverse-D8 Upslope Contributing Terrain**: Extracts Float32 terrain descriptors (`slope_deg`, `aspect_sin`, `aspect_cos`, `plan_curvature`, `profile_curvature`, D-infinity Topographic Wetness Index `twi`, Stream Power Index `spi`, Terrain Ruggedness Index `tri`) and aggregates upslope contributing terrain across **`0–100 m`**, **`100–300 m`**, and **`300–500 m`** bands via reverse D8 flow pointers without downhill contamination.
- **Two-Pass SAR Slope Disturbance (`ml/spatial_unet/sar_disturbance.py`)**: Processes orbit-consistent Sentinel-1 GRD VV/VH backscatter in linear power space (never arithmetic dB averaging) with local incidence angle (LIA), layover/shadow masking, 1 km forest reference rings, and two-pass confirmation (`Z_VH < -2.5` -> `potential_sar_disturbance`).
- **Leakage-Safe Optical Composites & Feature Store (`ml/spatial_unet/geospatial_features.py`)**: Computes dry-season Sentinel-2 L2A (`NDVI`, `NDWI`, `BSI`) using `SCL` + `s2cloudless` cloud masking with strict pre-event temporal cutoffs, `STRtree` spatial indexing for fault/road proximity, and exports the 1,878-segment feature store (`data/inventory/corridor_spatial_features.parquet`) and Cloud-Optimized GeoTIFF (`checkpoints/spatial_baseline_cog.tif` via `rio-cogeo`).
- **Spatial U-Net (`ml/spatial_unet/model.py`, `ml/train_spatial_baseline.py`)**: 14-channel PyTorch encoder–decoder U-Net trained with missing-modality binary validity masks and training-split-only normalization. Uncalibrated U-Net sigmoid outputs (`[0, 1]`) serve as spatial susceptibility priors and are strictly separated from calibrated posterior probabilities.

### 2. Hydrometeorological Quality Control & Orthogonal Hydrological Memory (Phase 2)
- **Multi-Source Ingestion & QC (`ml/temporal_engine/weather_qc.py`, `weather_adapters.py`)**: Normalizes rainfall observations to `mm`, enforces physical range bounds, temporal freshness thresholds, spatial residual outlier checks (`3.5 * MAD`), and cross-checks point gauges against satellite fields to flag stuck-zero sensors while preserving valid dry-season zeros.
- **Orthogonal Hydrological Memory (`ml/temporal_engine/temporal_features.py`)**: Computes non-overlapping short-term trigger accumulations (**`rain_1h`**, **`rain_3h`**, **`rain_24h`**) and exponentially decayed Antecedent Precipitation Indices:
  - **7-day API (`api_7d`)**: $\sum_{k=1}^{7} 0.85^{k} R_{t-k}$
  - **30-day API (`api_30d`)**: $\sum_{k=1}^{30} 0.92^{k} R_{t-k}$
- **Missing-Safe Soil Moisture (`ml/temporal_engine/smap_soil_moisture.py`)**: Integrates NASA SMAP surface/root-zone soil moisture with explicit missingness flags rather than zero-filling unavailable observations.

### 3. Spatial Generalization, Selective Monotonicity & Probability Calibration (Phase 3)
- **Spatially Buffered Cross-Validation (`ml/temporal_engine/spatial_cv.py`)**: Implements `SpatialCV` with geographic buffer exclusion zones to prevent spatial autocorrelation leakage between nearby road segments.
- **Selectively Monotonic XGBoost Booster (`ml/temporal_engine/xgboost_trainer.py`)**: Trains a gradient-boosted decision tree (`checkpoints/landslide_temporal_xgboost.json`) with **selective monotonic constraints** (enforcing non-decreasing hazard response on physical rainfall/slope triggers) and **native NaN split routing** for missing satellite/gauge modalities.
- **Out-of-Fold Platt Calibration & SLD Prior-Shift Adjustment (`ml/temporal_engine/calibration.py`)**: Fits a leakage-safe logistic Platt calibrator (`checkpoints/platt_calibrator.json`) on out-of-fold raw margins and applies **Saerens–Latinne–Decaestecker (SLD)** prior-shift adjustment so output probabilities reflect operational base rates rather than training-sample class balance.
- **Exact TreeSHAP Explainability**: Computes additive feature attributions in **raw-margin (log-odds) space** via native XGBoost `pred_contribs=True` (`expected_value + sum(shap_values) == raw_margin`).

### 4. Lean Production Runtime & Operational Alert State Machine (Phase 4)
- **Zero-PyTorch Production Inference (`backend/model_cache.py`)**: Loads `corridor_spatial_features.parquet`, the XGBoost Booster, and `platt_calibrator.json` once at startup without loading PyTorch into production RAM.
- **Persistent Four-Tier Alert State Machine (`backend/alert_state_machine.py`)**: Persists segment alert states (`GREEN` / `YELLOW` / `AMBER` / `RED`) in SQLite (`data/alert_state.db`) with 2-window hysteresis, cloudburst physical overrides, stale-weather preservation (never silently downgrading active alerts on missing data), and authenticated field-engineer verification.
- **Spatial-Temporal Citizen Report Deduplication (`backend/routers/citizen_reports.py`)**: Deduplicates crowd-sourced geotechnical reports (`tension_crack`, `slope_subsidence`, `rockfall`, `mud_discharge`, `retaining_wall_tilt`) in metric **`EPSG:32646`** within a **500 m radius** and **2-hour window**, persisting lifecycle and audit logs in SQLite/MongoDB.

### 5. Historical Backtesting, Qualification & Live Cutover (Phases 5–7)
- **Historical Monsoon Backtesting (`ml/replay_demo.py`, `backend/routers/replay.py`)**: Deterministic 60-frame monsoon replay and lead-time/false-alarm evaluation against 2018–2025 GSI inventory records.
- **Provenance-Aware Live Weather Poller (`backend/live_weather_poller.py`)**: Single-owner SQLite-leased scheduler polling `IMD_AWS` -> `GPM_IMERG` -> `MODEL_DERIVED_DATA` (Open-Meteo hourly precipitation + `soil_moisture_0_to_7cm`) -> `UNAVAILABLE`, strictly isolating historical NetCDF files from live operations.
- **Road-Graph Safe Routing (`backend/road_graph_router.py`)**: Constructs a `networkx` graph directly from the 1,878 `EPSG:32646` corridor geometries, excluding `RED` segments (`NO_SAFE_ROUTE` when all paths are blocked) and penalizing `AMBER` (`3.0x`) and `YELLOW` (`1.5x`).
- **Real-Time WebSocket & Command Center UI (`src/hooks/useLiveCorridorStream.ts`, `src/components/LiveSatelliteMap.tsx`)**: Streams live 1,878-segment `EPSG:4326` GeoJSON, dynamic hazard clusters, persisted citizen-report pins, and `safe-path` evacuation routes over `/ws/live-corridors` with explicit stale-snapshot banners.

---

## Project Structure

```text
├── backend/                     # FastAPI inference, weather poller, road-graph routing, WebSocket
│   ├── routers/                 # corridors, weather, routing, citizen_reports, inference, replay, sync
│   ├── alert_state_machine.py   # SQLite-persisted 4-tier hysteresis & HIL state machine
│   ├── live_weather_poller.py   # Lease-protected IMD/GPM/Open-Meteo weather poller
│   ├── model_cache.py           # Lean XGBoost + Platt + spatial Parquet cache
│   ├── road_graph_router.py     # NetworkX 1,878-segment hazard-aware router
│   └── main.py                  # FastAPI app + /ws/live-corridors
├── checkpoints/                 # XGBoost Booster, Platt calibrator, spatial COG, schema manifests
├── data/                        # GeoParquet spatial features, quality manifests, replay frames
├── docs/                        # Phase 7 mock audit & operations runbooks
├── ml/                          # Spatial U-Net, DEM/SAR pipelines, SpatialCV, XGBoost, Platt/SLD
├── src/                         # React 19 + TypeScript + Tailwind + Leaflet Command Center UI
├── tests/                       # 50 automated pytest tests across Phases 1–7
├── Dockerfile                   # Multi-stage Node 22 + Python 3.11 production container
├── docker-compose.yml           # Single-command container deployment
└── requirements.txt             # Pinned Python dependencies
```

---

## Deployment & Running

### Live Deployment
- **Frontend (Vercel):** https://drishti-ner-seven.vercel.app
- **Backend API (Render Blueprint):** Configured via `render.yaml` (`drishti-ner-api`, Docker runtime) and proxied from Vercel via `vercel.json` (`/api/*` and `/health`).

### Option 1: Cloud Deployment (Vercel + Render)
1. **Backend (Render):** Connect this repository in Render using the `render.yaml` Blueprint (builds `Dockerfile`, exposes `/health` on port `8000`).
2. **Frontend (Vercel):** Linked to `main` via `vercel.json` (`npm install --legacy-peer-deps`, `npm run build`, output `dist`).

### Option 2: Local Production Stack (Backend + Built Frontend)
```powershell
# 1. Start FastAPI backend (port 8000)
.venv\Scripts\python.exe -m uvicorn backend.main:app --host 0.0.0.0 --port 8000

# 2. Build & serve production frontend with /api and /ws proxy (port 3000)
npm install
npm run build
npm run preview -- --port 3000 --host 0.0.0.0
```

### Option 2: Docker Compose
```bash
docker compose up -d --build
```

### Verification Suite
```powershell
.venv\Scripts\python.exe -m pytest tests/ ml/spatial_unet/test_pipeline.py -v
npx tsc --noEmit
npm run build
```
