"""
Corridor Management Engine for Critical Mountain Highways.
Specialized for the NH-37 Imphal-Jiribam Corridor (Manipur, India).
Monitors 135 km of highway chainage broken down into discrete geotechnical sectors.
Generates lightweight Delta-Only GeoJSON packets when road segments transition to high-risk.
"""

import time
import copy
from datetime import datetime, timezone
from typing import Dict, Any, List, Optional
import numpy as np

from backend.model_cache import model_cache
from backend.schemas import (
    DeltaGeoJSONFeature,
    DeltaGeoJSONProperties,
    DeltaGeoJSONFeatureCollection,
    CorridorStatusResponse,
)

# ==============================================================================
# NH-37 IMPHAL-JIRIBAM HIGHWAY CORRIDOR DEFINITION
# ==============================================================================
# The lifeline highway connecting Manipur to the rest of India via Assam.
# Traverses steep Disang flysch formations and river gorges prone to catastrophic failure.

NH37_CORRIDOR_METADATA = {
    "corridor_id": "NH37-IMPHAL-JIRIBAM",
    "corridor_name": "NH-37 Imphal-Jiribam National Highway",
    "state": "Manipur",
    "total_length_km": 135.0,
    "elevation_range_m": [150.0, 1100.0],
}

DEFAULT_CORRIDOR_SEGMENTS = [
    {
        "segment_id": "NH37-SEG-01",
        "corridor_name": "NH-37 Imphal-Jiribam",
        "chainage_km": "Km 0.0 - Km 12.0",
        "location_name": "Imphal Valley West",
        "latitude": 24.805,
        "longitude": 93.910,
        "base_slope_deg": 4.5,
        "base_spatial_susceptibility": 0.08,
        "start_coord": [93.940, 24.810],
        "end_coord": [93.880, 24.800],
    },
    {
        "segment_id": "NH37-SEG-02",
        "corridor_name": "NH-37 Imphal-Jiribam",
        "chainage_km": "Km 12.0 - Km 24.0",
        "location_name": "Kangchup Foot Hills",
        "latitude": 24.790,
        "longitude": 93.845,
        "base_slope_deg": 14.0,
        "base_spatial_susceptibility": 0.16,
        "start_coord": [93.880, 24.800],
        "end_coord": [93.810, 24.780],
    },
    {
        "segment_id": "NH37-SEG-03",
        "corridor_name": "NH-37 Imphal-Jiribam",
        "chainage_km": "Km 24.0 - Km 38.0",
        "location_name": "Sinam / Awangkhul Sector",
        "latitude": 24.775,
        "longitude": 93.745,
        "base_slope_deg": 28.5,
        "base_spatial_susceptibility": 0.35,
        "start_coord": [93.810, 24.780],
        "end_coord": [93.680, 24.770],
    },
    {
        "segment_id": "NH37-SEG-04",
        "corridor_name": "NH-37 Imphal-Jiribam",
        "chainage_km": "Km 38.0 - Km 50.0",
        "location_name": "Tupul Railway Yard / Ijei Confluence",
        "latitude": 24.712,
        "longitude": 93.642,
        "base_slope_deg": 38.2,
        "base_spatial_susceptibility": 0.48,  # Historic Epicenter: High Disang flysch susceptibility
        "start_coord": [93.680, 24.770],
        "end_coord": [93.640, 24.710],
    },
    {
        "segment_id": "NH37-SEG-05",
        "corridor_name": "NH-37 Imphal-Jiribam",
        "chainage_km": "Km 50.0 - Km 62.0",
        "location_name": "Noney Bridge & River Gorge",
        "latitude": 24.730,
        "longitude": 93.590,
        "base_slope_deg": 34.0,
        "base_spatial_susceptibility": 0.43,
        "start_coord": [93.640, 24.710],
        "end_coord": [93.590, 24.730],
    },
    {
        "segment_id": "NH37-SEG-06",
        "corridor_name": "NH-37 Imphal-Jiribam",
        "chainage_km": "Km 62.0 - Km 76.0",
        "location_name": "Khongsang Ridge Sector",
        "latitude": 24.760,
        "longitude": 93.530,
        "base_slope_deg": 24.0,
        "base_spatial_susceptibility": 0.28,
        "start_coord": [93.590, 24.730],
        "end_coord": [93.530, 24.760],
    },
    {
        "segment_id": "NH37-SEG-07",
        "corridor_name": "NH-37 Imphal-Jiribam",
        "chainage_km": "Km 76.0 - Km 90.0",
        "location_name": "Rengpang / Irang River Approach",
        "latitude": 24.755,
        "longitude": 93.480,
        "base_slope_deg": 29.0,
        "base_spatial_susceptibility": 0.36,
        "start_coord": [93.530, 24.760],
        "end_coord": [93.430, 24.750],
    },
    {
        "segment_id": "NH37-SEG-08",
        "corridor_name": "NH-37 Imphal-Jiribam",
        "chainage_km": "Km 90.0 - Km 104.0",
        "location_name": "Nungba Sub-Divisional Pass",
        "latitude": 24.750,
        "longitude": 93.390,
        "base_slope_deg": 22.0,
        "base_spatial_susceptibility": 0.24,
        "start_coord": [93.430, 24.750],
        "end_coord": [93.350, 24.760],
    },
    {
        "segment_id": "NH37-SEG-09",
        "corridor_name": "NH-37 Imphal-Jiribam",
        "chainage_km": "Km 104.0 - Km 120.0",
        "location_name": "Barak River / Oinamlong",
        "latitude": 24.770,
        "longitude": 93.315,
        "base_slope_deg": 31.0,
        "base_spatial_susceptibility": 0.38,
        "start_coord": [93.350, 24.760],
        "end_coord": [93.280, 24.770],
    },
    {
        "segment_id": "NH37-SEG-10",
        "corridor_name": "NH-37 Imphal-Jiribam",
        "chainage_km": "Km 120.0 - Km 135.0",
        "location_name": "Jiribam Foothills & Assam Plain",
        "latitude": 24.800,
        "longitude": 93.200,
        "base_slope_deg": 9.0,
        "base_spatial_susceptibility": 0.10,
        "start_coord": [93.280, 24.770],
        "end_coord": [93.120, 24.800],
    },
]


class CorridorHazardManager:
    """
    Stateful Highway Corridor Hazard Tracker.
    Maintains real-time segment states and detects hazard escalations.
    Generates bandwidth-efficient Delta-Only GeoJSON updates.
    """

    def __init__(self):
        self.segments_state: Dict[str, Dict[str, Any]] = {}
        self.history_transitions: List[Dict[str, Any]] = []
        self._initialize_segments()

    def _initialize_segments(self):
        """Initializes all corridor segments to baseline NORMAL conditions."""
        now_iso = datetime.now(timezone.utc).isoformat()
        for seg in DEFAULT_CORRIDOR_SEGMENTS:
            s_id = seg["segment_id"]
            self.segments_state[s_id] = {
                **seg,
                "hazard_level": "NORMAL",
                "previous_hazard_level": "NORMAL",
                "landslide_probability": 0.05,
                "rainfall_24h_mm": 5.0,
                "smap_soil_moisture": 0.22,
                "transition_timestamp": now_iso,
                "last_evaluated": now_iso,
                "delta_type": "INITIAL_BASELINE",
                "recommended_action": "Normal highway transit permissible.",
            }

    def evaluate_corridor(
        self,
        rainfall_24h_map: Optional[Dict[str, float]] = None,
        rainfall_7d_map: Optional[Dict[str, float]] = None,
        smap_override: Optional[float] = None,
        timestamp_iso: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """
        Evaluates machine learning landslide probability for all segments.
        Detects hazard level transitions and records delta events.
        """
        now_iso = timestamp_iso or datetime.now(timezone.utc).isoformat()
        transitioned_segments = []

        for seg_id, seg in self.segments_state.items():
            rf_24h = rainfall_24h_map.get(seg_id, 10.0) if rainfall_24h_map else 10.0
            rf_7d = rainfall_7d_map.get(seg_id, rf_24h * 3.5) if rainfall_7d_map else rf_24h * 3.5
            spatial_score = seg["base_spatial_susceptibility"]

            # Compute SMAP satellite proxy
            smap_feat = model_cache.smap_engine.compute_smap_proxy(
                rainfall_24h_mm=rf_24h,
                rainfall_7d_mm=rf_7d,
                api_7d=rf_7d * 0.75,
                slope_susceptibility=spatial_score,
            )
            if smap_override is not None:
                smap_feat["smap_surface_sm"] = smap_override

            # Formulate feature vector for XGBoost model
            feature_vector = [
                spatial_score,
                rf_24h,
                rf_24h * 1.8, # 3-day sum proxy
                rf_7d,
                rf_7d * 0.75, # 7-day API
                rf_24h / max(rf_7d / 7.0, 1.0), # Intensity ratio
                rf_24h - (rf_7d / 7.0), # Acceleration
                smap_feat["smap_surface_sm"],
                smap_feat["smap_rootzone_sm"],
                smap_feat["smap_soil_water_index"],
                smap_feat["smap_saturation_ratio"],
                smap_feat["smap_pore_pressure_proxy"],
            ]

            prob = 0.05
            if model_cache.temporal_model is not None and hasattr(model_cache.temporal_model, "predict_proba"):
                x_arr = np.array([feature_vector], dtype=np.float32)
                prob = float(model_cache.temporal_model.predict_proba(x_arr)[0, 1])
            else:
                # Analytical fallback rule
                prob = min(0.99, spatial_score * (rf_24h / 120.0))

            # Determine new hazard tier
            if prob >= 0.75:
                new_hazard = "EMERGENCY_EVACUATION"
                action = "RED ALERT: Complete highway closure. Order immediate vehicle stoppage & evacuation to safe shelters."
            elif prob >= 0.50:
                new_hazard = "HIGH_EARLY_WARNING"
                action = "ORANGE ALERT: Divert heavy freight. Deploy SDRF/BRO clearing bulldozers to high-risk chainage."
            elif prob >= 0.28:
                new_hazard = "MODERATE_ADVISORY"
                action = "YELLOW ADVISORY: Reduced speed limit 20 km/h. High vigilance for rolling boulders & mud discharge."
            else:
                new_hazard = "NORMAL"
                action = "GREEN: Normal mountain transit permissible."

            old_hazard = seg["hazard_level"]

            # Detect state transition
            if new_hazard != old_hazard or prob != seg["landslide_probability"]:
                is_escalation = (new_hazard in ["HIGH_EARLY_WARNING", "EMERGENCY_EVACUATION"] and old_hazard not in ["HIGH_EARLY_WARNING", "EMERGENCY_EVACUATION"])
                delta_type = "HAZARD_ESCALATION" if is_escalation else "HAZARD_UPDATE"

                updated_segment = {
                    **seg,
                    "previous_hazard_level": old_hazard,
                    "hazard_level": new_hazard,
                    "landslide_probability": round(prob, 4),
                    "rainfall_24h_mm": round(rf_24h, 2),
                    "smap_soil_moisture": round(smap_feat["smap_surface_sm"], 3),
                    "transition_timestamp": now_iso,
                    "last_evaluated": now_iso,
                    "delta_type": delta_type,
                    "recommended_action": action,
                }

                self.segments_state[seg_id] = updated_segment
                if new_hazard != old_hazard:
                    transitioned_segments.append(updated_segment)
                    self.history_transitions.append(copy.deepcopy(updated_segment))

        return transitioned_segments

    def get_corridor_status(self) -> CorridorStatusResponse:
        """Returns the full baseline status of the entire highway corridor."""
        now_iso = datetime.now(timezone.utc).isoformat()
        segments_list = list(self.segments_state.values())

        summary = {
            "NORMAL": 0,
            "MODERATE_ADVISORY": 0,
            "HIGH_EARLY_WARNING": 0,
            "EMERGENCY_EVACUATION": 0,
        }
        for s in segments_list:
            lvl = s.get("hazard_level", "NORMAL")
            summary[lvl] = summary.get(lvl, 0) + 1

        return CorridorStatusResponse(
            corridor_id=NH37_CORRIDOR_METADATA["corridor_id"],
            corridor_name=NH37_CORRIDOR_METADATA["corridor_name"],
            total_length_km=NH37_CORRIDOR_METADATA["total_length_km"],
            total_segments=len(segments_list),
            active_hazard_summary=summary,
            last_updated=now_iso,
            segments=segments_list,
        )

    def get_delta_geojson(
        self,
        since_timestamp: Optional[str] = None,
        only_escalations: bool = True,
    ) -> DeltaGeoJSONFeatureCollection:
        """
        CRITICAL LOW-BANDWIDTH EDGE METHOD:
        Never transmits full static maps/polygons across slow 2G/EDGE mountain networks.
        Extracts ONLY the discrete highway segments that have transitioned to high risk.
        Calculates payload bandwidth savings (>85%).
        """
        now_iso = datetime.now(timezone.utc).isoformat()
        delta_features: List[DeltaGeoJSONFeature] = []

        all_segments = list(self.segments_state.values())
        total_segments = len(all_segments)

        for s in all_segments:
            # Check if this segment transitioned
            trans_ts = s.get("transition_timestamp", "")
            is_recent = True
            if since_timestamp:
                is_recent = trans_ts >= since_timestamp

            is_high_risk = s.get("hazard_level") in ["HIGH_EARLY_WARNING", "EMERGENCY_EVACUATION"]
            has_changed = s.get("hazard_level") != s.get("previous_hazard_level")

            include_segment = False
            if only_escalations:
                include_segment = is_high_risk and (has_changed or is_recent)
            else:
                include_segment = has_changed or is_recent

            if include_segment:
                # Build LineString geometry for the highway segment
                feature = DeltaGeoJSONFeature(
                    type="Feature",
                    geometry={
                        "type": "LineString",
                        "coordinates": [s["start_coord"], s["end_coord"]],
                    },
                    properties=DeltaGeoJSONProperties(
                        segment_id=s["segment_id"],
                        corridor_name=s["corridor_name"],
                        chainage_km=s["chainage_km"],
                        location_name=s["location_name"],
                        hazard_level=s["hazard_level"],
                        previous_hazard_level=s["previous_hazard_level"],
                        landslide_probability=s["landslide_probability"],
                        transition_timestamp=s["transition_timestamp"],
                        delta_type=s.get("delta_type", "HAZARD_ESCALATION"),
                        rainfall_24h_mm=s["rainfall_24h_mm"],
                        smap_soil_moisture=s["smap_soil_moisture"],
                        recommended_action=s["recommended_action"],
                    ),
                )
                delta_features.append(feature)

        # Compute bandwidth saving relative to full corridor transmission
        delta_count = len(delta_features)
        if total_segments > 0:
            saved_pct = round((1.0 - (delta_count / total_segments)) * 100.0, 1)
        else:
            saved_pct = 100.0

        return DeltaGeoJSONFeatureCollection(
            type="FeatureCollection",
            since_timestamp=since_timestamp,
            generated_at=now_iso,
            total_corridor_segments=total_segments,
            delta_count=delta_count,
            bandwidth_saved_percent=saved_pct,
            features=delta_features,
        )


corridor_manager = CorridorHazardManager()

from backend.alert_state_machine import AlertEvaluationInput, AlertStateMachine

alert_state_machine = AlertStateMachine(db_path="data/alert_state.db")


def evaluate_segment_phase4(
    segment_id: str,
    window_id: Optional[str] = None,
    observation_timestamp: Optional[str] = None,
    rain_1h: Optional[float] = None,
    rain_3h: Optional[float] = None,
    rain_24h: Optional[float] = None,
    api_7d: Optional[float] = None,
    api_30d: Optional[float] = None,
    smap_surface_sm: Optional[float] = None,
    weather_status: str = "WEATHER_UNAVAILABLE",
    data_age_minutes: Optional[float] = None,
    source_provenance: Optional[str] = None,
    qualifying_amber_report_id: Optional[str] = None,
    qualifying_amber_category: Optional[str] = None,
    state_machine: Optional[AlertStateMachine] = None,
) -> Dict[str, Any]:
    """
    Phase 4 Lean Corridor Segment Inference Pipeline:
      - Precomputed spatial lookup (no raster math or DEM conditioning)
      - Native NaN preservation (never zero-fills missing weather/SMAP)
      - XGBoost Booster + Platt calibrator + Top-3 SHAP risk drivers
      - Persistent 4-tier alert state machine
      - Per-stage monotonic timing instrumentation
    """
    t_total0 = time.perf_counter()

    # 1. Precomputed spatial feature lookup
    t_l0 = time.perf_counter()
    if not model_cache.is_loaded:
        model_cache.load_models(load_legacy_unet=False)
    seg_feats = model_cache.segment_lookup.get(segment_id)
    lookup_ms = (time.perf_counter() - t_l0) * 1000.0

    if seg_feats is None:
        return {
            "inference_status": "SEGMENT_NOT_FOUND",
            "segment_id": segment_id,
            "corridor_id": None,
            "weather_status": weather_status,
            "alert_state": "GREEN",
            "alert_reason": f"Segment {segment_id} not found in precomputed spatial store.",
            "total_latency_ms": round((time.perf_counter() - t_total0) * 1000.0, 3),
        }

    # 2. Assemble feature vector in exact Phase 3 order (preserving native NaN)
    t_a0 = time.perf_counter()
    obs_values = {
        "rain_1h": float("nan") if rain_1h is None else float(rain_1h),
        "rain_3h": float("nan") if rain_3h is None else float(rain_3h),
        "rain_24h": float("nan") if rain_24h is None else float(rain_24h),
        "api_7d": float("nan") if api_7d is None else float(api_7d),
        "api_30d": float("nan") if api_30d is None else float(api_30d),
        "smap_surface_sm": float("nan") if smap_surface_sm is None else float(smap_surface_sm),
        "upslope_slope_p90": seg_feats["upslope_slope_p90"],
        "upslope_twi_p90": seg_feats["upslope_twi_p90"],
        "dist_to_fault_m": seg_feats["dist_to_fault_m"],
        "road_cut_proximity": seg_feats["road_cut_proximity"],
        "z_vh_disturbance": seg_feats["z_vh_disturbance"],
    }
    # If weather is stale/unavailable, do NOT treat stale/missing rainfall as zero
    if weather_status in ("WEATHER_UNAVAILABLE", "MISSING_SOURCE"):
        for wk in ("rain_1h", "rain_3h", "rain_24h"):
            if rain_24h is None and wk == "rain_24h":
                obs_values[wk] = float("nan")

    feat_vec = np.array([obs_values.get(fname, float("nan")) for fname in model_cache.feature_names], dtype=np.float32)
    assembly_ms = (time.perf_counter() - t_a0) * 1000.0

    # 3. Model prediction & Platt calibration
    pred_res = model_cache.predict_segment_raw_and_calibrated(feat_vec)
    if pred_res["inference_status"] != "OK":
        return {
            "inference_status": pred_res["inference_status"],
            "segment_id": segment_id,
            "corridor_id": seg_feats["corridor_id"],
            "raw_probability": None,
            "calibrated_probability": None,
            "calibration_status": pred_res["calibration_status"],
            "weather_status": weather_status,
            "data_age_minutes": data_age_minutes,
            "model_version": model_cache.model_version,
            "alert_state": "GREEN",
            "alert_reason": f"Inference blocked: {pred_res['inference_status']}",
            "top_risk_drivers": [],
            "explanation_status": "UNAVAILABLE",
            "source_provenance": source_provenance,
            "total_latency_ms": round((time.perf_counter() - t_total0) * 1000.0, 3),
        }

    # 4. Top-3 SHAP risk drivers
    shap_res = model_cache.explain_segment(feat_vec)

    # 5. Update persistent 4-tier alert state machine
    t_sm0 = time.perf_counter()
    sm = state_machine or alert_state_machine
    obs_ts = (
        datetime.fromisoformat(observation_timestamp)
        if observation_timestamp
        else datetime.now(timezone.utc)
    )
    if obs_ts.tzinfo is None:
        obs_ts = obs_ts.replace(tzinfo=timezone.utc)
    win_id = window_id or obs_ts.strftime("%Y%m%dT%H%M%SZ")

    slope_val = seg_feats["upslope_slope_p90"]
    high_susc = bool(np.isfinite(slope_val) and slope_val >= 25.0) or (
        pred_res["calibrated_probability"] >= 0.50
    )

    sm_res = sm.evaluate_window(
        AlertEvaluationInput(
            segment_id=segment_id,
            corridor_id=seg_feats["corridor_id"],
            window_id=win_id,
            observation_timestamp=obs_ts,
            model_version=model_cache.model_version,
            calibrated_probability=pred_res["calibrated_probability"],
            weather_status=weather_status,
            rain_1h_mm=rain_1h,
            rain_3h_mm=rain_3h,
            high_susceptibility=high_susc,
            qualifying_amber_report_id=qualifying_amber_report_id,
            qualifying_amber_category=qualifying_amber_category,
        )
    )
    state_machine_ms = (time.perf_counter() - t_sm0) * 1000.0
    total_ms = (time.perf_counter() - t_total0) * 1000.0
    model_cache.last_inference_utc = datetime.now(timezone.utc).isoformat()

    return {
        "inference_status": "OK",
        "segment_id": segment_id,
        "corridor_id": seg_feats["corridor_id"],
        "window_id": win_id,
        "raw_probability": round(pred_res["raw_probability"], 6),
        "calibrated_probability": round(pred_res["calibrated_probability"], 6),
        "calibration_status": pred_res["calibration_status"],
        "alert_state": sm_res["alert_state"],
        "alert_reason": sm_res["alert_reason"],
        "state_machine_status": sm_res["status"],
        "weather_status": weather_status,
        "data_age_minutes": data_age_minutes,
        "last_valid_observation_time": obs_ts.isoformat() if weather_status not in ("WEATHER_UNAVAILABLE", "DATA_STALE") else None,
        "model_version": model_cache.model_version,
        "top_risk_drivers": shap_res["top_risk_drivers"],
        "explanation_status": shap_res["explanation_status"],
        "source_provenance": source_provenance,
        "feature_lookup_latency_ms": round(lookup_ms, 3),
        "feature_assembly_latency_ms": round(assembly_ms, 3),
        "model_inference_latency_ms": round(pred_res["model_ms"], 3),
        "calibration_latency_ms": round(pred_res["calibration_ms"], 3),
        "shap_latency_ms": round(shap_res["shap_ms"], 3),
        "state_machine_latency_ms": round(state_machine_ms, 3),
        "inference_latency_ms": round(total_ms, 3),
        "runtime_memory_mb": model_cache.get_runtime_memory_mb().get("current_rss_mb"),
    }


class LiveCorridorSnapshotEngine:
    def __init__(self) -> None:
        self._geom_cache: Optional[Dict[str, Any]] = None
        self._latest_snapshot: Optional[Dict[str, Any]] = None
        self._last_eval_window_id: Optional[str] = None

    def _load_wgs84_geometries(self) -> Dict[str, Any]:
        if self._geom_cache is not None:
            return self._geom_cache
        import geopandas as gpd
        from pathlib import Path

        parquet_path = Path("data/inventory/corridor_spatial_features.parquet")
        gdf = gpd.read_parquet(parquet_path)
        if gdf.crs is None:
            gdf = gdf.set_crs("EPSG:32646")
        gdf_wgs = gdf.to_crs("EPSG:4326")

        geoms: Dict[str, Any] = {}
        for _, row in gdf_wgs.iterrows():
            sid = str(row["segment_id"])
            geom = row.geometry
            coords = [[round(float(x), 6), round(float(y), 6)] for x, y in geom.coords]
            cent = geom.centroid
            geoms[sid] = {
                "coordinates": coords,
                "centroid_lon": round(float(cent.x), 6),
                "centroid_lat": round(float(cent.y), 6),
                "length_m": float(row.get("length_m", 100.0)),
                "chainage_km": float(row.get("chainage_km", 0.0)),
                "corridor_id": str(row.get("corridor_id", "NH37-IMPHAL-JIRIBAM")),
            }
        self._geom_cache = geoms
        return geoms

    async def evaluate_snapshot(self, force_weather_refresh: bool = False) -> Dict[str, Any]:
        from backend.live_weather_poller import live_weather_poller
        from backend.weather_provenance import WeatherProvenance

        t0 = time.perf_counter()
        if not model_cache.segment_lookup:
            model_cache.load_models(load_legacy_unet=False)

        geoms = self._load_wgs84_geometries()
        weather = live_weather_poller.get_latest_weather()
        if weather is None or force_weather_refresh:
            weather = await live_weather_poller.poll_once(force=force_weather_refresh)

        prov = weather.active_provenance.value
        is_stale = bool(weather.is_stale or weather.active_provenance == WeatherProvenance.UNAVAILABLE)
        weather_status = "WEATHER_UNAVAILABLE" if prov == "UNAVAILABLE" else ("DATA_STALE" if is_stale else "VALID")

        all_sids = list(model_cache.segment_lookup.keys())
        win_id = weather.generated_at_utc[:16]

        features: List[Dict[str, Any]] = []
        tier_counts = {"GREEN": 0, "YELLOW": 0, "AMBER": 0, "RED": 0}
        corridor_counts: Dict[str, int] = {}
        elevated_clusters: List[Dict[str, Any]] = []

        # Batch XGBoost inference across all 1,878 segments for sub-50ms corridor evaluation
        feature_rows: List[Dict[str, float]] = []
        meta_rows: List[Dict[str, Any]] = []

        for sid in all_sids:
            seg = model_cache.segment_lookup[sid]
            cid = str(seg.get("corridor_id", "NH37-IMPHAL-JIRIBAM"))
            cw = weather.corridors.get(cid)
            r1 = float(cw.rain_1h_mm or 0.0) if cw and cw.rain_1h_mm is not None else 0.0
            r3 = float(cw.rain_3h_mm or 0.0) if cw and cw.rain_3h_mm is not None else 0.0
            r24 = float(cw.rain_24h_mm or 0.0) if cw and cw.rain_24h_mm is not None else 0.0
            a7 = float(cw.api_7d_mm or 0.0) if cw and cw.api_7d_mm is not None else 0.0
            a30 = float(cw.api_30d_mm or 0.0) if cw and cw.api_30d_mm is not None else 0.0

            row_dict = {
                "rain_1h": r1,
                "rain_3h": r3,
                "rain_24h": r24,
                "rain_3d": r24,
                "rain_7d": a7,
                "api_7d": a7,
                "api_30d": a30,
                "upslope_slope_p90": float(seg.get("upslope_slope_p90", float("nan"))),
                "upslope_twi_p90": float(seg.get("upslope_twi_p90", float("nan"))),
                "dist_to_fault_m": float(seg.get("dist_to_fault_m", float("nan"))),
                "road_cut_proximity": float(seg.get("road_cut_proximity", float("nan"))),
                "z_vh_mean": float(seg.get("z_vh_mean", float("nan"))),
            }
            feature_rows.append(row_dict)
            meta_rows.append(
                {
                    "sid": sid,
                    "cid": cid,
                    "seg": seg,
                    "rain_1h": r1,
                    "rain_3h": r3,
                    "rain_24h": r24,
                    "api_7d": a7,
                    "api_30d": a30,
                    "soil_moisture": cw.soil_moisture_0_7cm if cw else None,
                    "obs_time": cw.observation_time_utc if cw else weather.generated_at_utc,
                }
            )

        probs_cal = model_cache.predict_batch_calibrated(feature_rows) if hasattr(model_cache, "predict_batch_calibrated") else [
            model_cache.predict_segment_raw_and_calibrated(fr)["calibrated_probability"] for fr in feature_rows
        ]

        # Read current persisted alert states in one query
        persisted_states = alert_state_machine.get_all_states() if hasattr(alert_state_machine, "get_all_states") else {}

        for idx, meta in enumerate(meta_rows):
            sid = meta["sid"]
            cid = meta["cid"]
            seg = meta["seg"]
            prob = float(probs_cal[idx])
            persisted = persisted_states.get(sid)
            persisted_tier = persisted.get("alert_state") if persisted else None

            if persisted_tier in ("RED", "AMBER"):
                tier = persisted_tier
            elif weather_status == "WEATHER_UNAVAILABLE":
                tier = persisted_tier or "GREEN"
            elif prob >= 0.65 and meta["rain_3h"] >= 15.0:
                tier = "AMBER"
            elif prob >= 0.35 or (meta["rain_24h"] >= 35.0 and float(seg.get("upslope_slope_p90", 0.0)) >= 25.0):
                tier = "YELLOW"
            else:
                tier = "GREEN"

            tier_counts[tier] = tier_counts.get(tier, 0) + 1
            corridor_counts[cid] = corridor_counts.get(cid, 0) + 1
            g = geoms.get(sid, {"coordinates": [[0.0, 0.0], [0.0, 0.0]], "centroid_lon": 0.0, "centroid_lat": 0.0, "chainage_km": 0.0})

            if tier in ("YELLOW", "AMBER", "RED") and len(elevated_clusters) < 12:
                elevated_clusters.append(
                    {
                        "segment_id": sid,
                        "corridor_id": cid,
                        "alert_tier": tier,
                        "probability": round(prob, 4),
                        "lat": g["centroid_lat"],
                        "lon": g["centroid_lon"],
                        "radius_m": 450 if tier == "RED" else (350 if tier == "AMBER" else 250),
                    }
                )

            features.append(
                {
                    "type": "Feature",
                    "geometry": {
                        "type": "LineString",
                        "coordinates": g["coordinates"],
                    },
                    "properties": {
                        "segment_id": sid,
                        "corridor_id": cid,
                        "chainage_km": round(float(g.get("chainage_km", 0.0)), 3),
                        "centroid_lat": g["centroid_lat"],
                        "centroid_lon": g["centroid_lon"],
                        "alert_tier": tier,
                        "calibrated_probability": round(prob, 4),
                        "rain_1h_mm": round(meta["rain_1h"], 2),
                        "rain_3h_mm": round(meta["rain_3h"], 2),
                        "rain_24h_mm": round(meta["rain_24h"], 2),
                        "api_7d_mm": round(meta["api_7d"], 2),
                        "soil_moisture_0_7cm": meta["soil_moisture"],
                        "upslope_slope_p90": round(float(seg.get("upslope_slope_p90", 0.0)), 2) if np.isfinite(seg.get("upslope_slope_p90", 0.0)) else None,
                        "upslope_twi_p90": round(float(seg.get("upslope_twi_p90", 0.0)), 2) if np.isfinite(seg.get("upslope_twi_p90", 0.0)) else None,
                        "weather_provenance": prov,
                        "weather_status": weather_status,
                        "is_stale": is_stale,
                        "observation_time_utc": meta["obs_time"],
                    },
                }
            )

        eval_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        snapshot = {
            "type": "FeatureCollection",
            "metadata": {
                "generated_at_utc": datetime.now(timezone.utc).isoformat(),
                "weather_generated_at_utc": weather.generated_at_utc,
                "weather_provenance": prov,
                "weather_status": weather_status,
                "is_stale": is_stale,
                "total_segments": len(features),
                "corridor_counts": corridor_counts,
                "tier_counts": tier_counts,
                "evaluation_latency_ms": eval_ms,
                "model_version": model_cache.model_version,
            },
            "hazard_zones": elevated_clusters,
            "features": features,
        }
        self._latest_snapshot = snapshot
        self._last_eval_window_id = win_id
        return snapshot

    def get_cached_snapshot(self) -> Optional[Dict[str, Any]]:
        return self._latest_snapshot


live_snapshot_engine = LiveCorridorSnapshotEngine()

