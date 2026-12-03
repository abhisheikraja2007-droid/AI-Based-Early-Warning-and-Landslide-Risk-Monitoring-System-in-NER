# Phase 6 — Reproducible Data Ingestion Guide

## 1. Google Earth Engine (DEM, Sentinel-1, Sentinel-2)
```powershell
uv pip install --python .venv\Scripts\python.exe earthengine-api
earthengine authenticate
.venv\Scripts\python.exe -m ml.spatial_unet.fetch_ner_rasters --project YOUR_EE_PROJECT_ID
```
- **DEM**: `COPERNICUS/DEM/GLO30` (30 m DSM, EGM2008; not a bare-earth DTM).
- **Sentinel-1**: `COPERNICUS/S1_GRD` (`IW`, `VV`/`VH`, orbit-consistent grouping).
- **Sentinel-2**: `COPERNICUS/S2_SR_HARMONIZED` (SCL + `s2cloudless` masking).

## 2. Geological Fault Vectors
Place an authorized GSI Bhukosh export at `data/inventory/gsi_faults.geojson` and run:
```powershell
.venv\Scripts\python.exe -m ml.spatial_unet.fetch_ner_rasters --validate-only
```

## 3. Sub-Daily Weather & SMAP
- **IMD AWS/ARG**: Parsed via `ml/temporal_engine/weather_adapters.py::IMDAWSAdapter`.
- **GPM IMERG Early**: Parsed via `ml/temporal_engine/weather_adapters.py::GPMIMERGEarlyAdapter`.
- **Environment Variables**: `ENGINEER_AUTH_TOKENS` (never commit tokens or credentials).
