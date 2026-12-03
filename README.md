# 🏔️ DRISHTI-NER — AI-Based Early Warning & Landslide Risk Monitoring System in NER

![Python](https://img.shields.io/badge/Python-3.11%2B-blue?style=for-the-badge&logo=python)
![FastAPI](https://img.shields.io/badge/FastAPI-0.110%2B-009688?style=for-the-badge&logo=fastapi)
![React](https://img.shields.io/badge/React-18%2B-61DAFB?style=for-the-badge&logo=react)
![Tailwind CSS](https://img.shields.io/badge/Tailwind-CSS-38B2AC?style=for-the-badge&logo=tailwind-css)
![SIH](https://img.shields.io/badge/Smart_India_Hackathon-2024%2F2025-orange?style=for-the-badge)

An enterprise multi-hazard AI early warning and geospatial landslide risk intelligence platform engineered specifically for the steep, fragile terrain of the **North Eastern Region (NER) of India** (e.g., Imphal-Jiribam corridor, NH-37 / NH-2).

---

## 📌 Architecture & Modules
- **Dual-Engine Predictive Pipeline**:
  - **Spatial Baseline**: Terrain steepness, geotechnical lithology, historical landslide inventories, and fault proximity.
  - **Temporal Dynamic Engine**: High-cadence satellite precipitation (GPM/IMERG), SMAP soil moisture anomalies, and live IoT sensor arrays.
- **Corridor Safety Matrix**: Automated risk categorization of critical highway segments into Green (Safe), Yellow (Caution), and Red (High Probability) with automated evacuation buffer zones.
- **Emergency Dispatch & Citizen Broadcast**: Automated multi-lingual SMS alerts, emergency rescue dispatch dispatchers, and citizen crowdsourced hazard reporting.

---

## 📂 Project Structure
```text
AIML hackacthon SIH26 1/
├── backend/                   # FastAPI high-throughput geospatial inference API
│   ├── routers/               # Corridors, inference, sensors, and telemetry endpoints
│   ├── config.py              # Geospatial and API configurations
│   └── model_cache.py         # In-memory LRU model weight cache
├── data/                      # Historical inventories, geojson corridors, and delta steps
├── ml/                        # Training pipelines, spatial baseline, and temporal models
├── src/                       # React + TypeScript command center dashboard
├── DRISHTI_NER_Project_Proposal.docx # Full research & grant project proposal
└── README.md                  # System documentation
```

---

## 🚀 Running Locally

### Backend
```bash
cd backend
pip install -r requirements.txt
uvicorn main:app --reload --port 8000
```

### Frontend Dashboard
```bash
npm install
npm run dev
```

---

## 🛰️ Phase 1: Hydrologically Conditioned Spatial Baseline & Upslope Wedges

### Offline Spatial Processing Modules
- `ml/spatial_unet/fetch_ner_rasters.py`, `aoi_builder.py`, `raster_validation.py`: Tiled Google Earth Engine acquisition for Copernicus GLO-30 DEM (`COPERNICUS/DEM/GLO30`), Sentinel-2 L2A dry-season composites (`COPERNICUS/S2_SR_HARMONIZED` with SCL + `s2cloudless` masking), orbit-consistent Sentinel-1 GRD VV/VH (`COPERNICUS/S1_GRD`), GSI fault ingestion, reference-grid alignment, and provenance manifest (`data/inventory/spatial_acquisition_manifest.json`).
- `ml/spatial_unet/dem_conditioning.py`: Dynamic metric UTM projection selection, selective depression breaching (`WhiteboxTools.breach_depressions_least_cost`), Float32 terrain derivatives (`slope_deg`, `aspect_sin/cos`, `plan/profile_curvature`, D-inf `twi`, `spi`, `tri`), D8 pointer generation, and reverse D8 upslope wedge extraction across `0–100 m`, `100–300 m`, and `300–500 m` bands for 100 m road segments (`NH-37`, `NH-2`).
- `ml/spatial_unet/sar_disturbance.py`: Orbit-consistent, acquisition-aware Sentinel-1 `Z_VH` computation with 1 km forest reference rings, LIA/layover/shadow masking, and two-pass confirmation (`potential_sar_disturbance`).
- `ml/spatial_unet/geospatial_features.py`: Dry-season Sentinel-2 composites (`NDVI`, `NDWI`, `BSI` with temporal leakage cutoff), `STRtree` fault/road proximity, and GeoParquet feature-store export (`data/inventory/corridor_spatial_features.parquet`).
- `ml/spatial_unet/dataset.py` & `ml/train_spatial_baseline.py`: Training-only normalization preserving binary validity masks, missing-modality handling, and strict `rio-cogeo` COG export (`checkpoints/spatial_baseline_cog.tif`).

### Artifact Semantics
- **Actual observations**: Raw Sentinel-1/2 and GSI inventory records.
- **Derived terrain features**: Conditioned DEM derivatives & D8/D-inf upslope aggregations.
- **SAR disturbance indicators**: `Z_VH < -2.5` two-pass anomalies (`potential_sar_disturbance`, not confirmed excavation).
- **Model susceptibility scores**: Uncalibrated U-Net sigmoid outputs (`[0, 1]`), distinct from statistically calibrated landslide probabilities.

### CLI & Tests
```bash
python -m ml.spatial_unet.dem_conditioning --dry-run
python -m ml.spatial_unet.sar_disturbance --dry-run
python ml/train_spatial_baseline.py --build-feature-store
pytest tests/ ml/spatial_unet/test_pipeline.py backend/test_backend.py -v
```
