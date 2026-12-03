export type ThreatLevel = 'STAGE-1 NORMAL' | 'STAGE-2 WATCH' | 'STAGE-3 WARNING' | 'STAGE-4 EVAC';

export interface CorridorSegment {
  id: number;
  name: string;
  kmRange: string;
  startKm: number;
  endKm: number;
  stabilityScore: number; // 0 to 1 (0.02 = critical hazard, 0.98 = safe)
  status: 'safe' | 'watch' | 'critical';
  sectorName: string;
  elevationMsl: number;
  coords: { lat: number; lng: number };
  porePressureKPa: number;
  displacementMmDay: number;
  rainfall7DayMm: number;
  soilMoisturePct: number;
  slopeAngleDeg: number;
  vulnerabilityFactor: number;
  activeHazards?: string[];
  detourAvailable: boolean;
}

export interface TelemetryNode {
  id: string;
  type: 'Piezometer' | 'InSAR Reflector' | 'Doppler Rain Gauge' | 'Tiltmeter' | 'SMAP Soil Probe' | 'Seismic Geophone';
  location: string;
  kmMarker: number;
  sector: string;
  status: 'active' | 'warning' | 'alert' | 'offline';
  batteryPct: number;
  lastReading: string;
  value: number;
  unit: string;
  threshold: number;
  trend: 'rising' | 'steady' | 'dropping';
  readingsHistory: number[];
}

export interface ShapFactor {
  id: string;
  name: string;
  value: string;
  contribution: number; // 0 to 100 for bar display
  impact: '+2.91 (Severe)' | '+1.84 (High)' | '+0.62 (Elevated)' | '+0.38 (Positive)' | string;
  color: 'secondary' | 'tertiary' | 'primary';
  description: string;
}

export interface EvacuationRoute {
  id: string;
  name: string;
  type: 'blocked' | 'safe_detour' | 'high_ridge_alt';
  distanceKm: number;
  transitMins: number;
  hazardsAvoided: number;
  status: 'CLEAR' | 'IMPASSABLE' | 'RESTRICTED';
  origin: string;
  destination: string;
  elevationGainM: number;
  shelterCapacity: number;
  shelterOccupied: number;
  routeHighlights: string[];
}

export interface IncidentReport {
  id: string;
  timestamp: string;
  type: string;
  sector: string;
  kmMarker: number;
  status: 'VERIFIED_ACTIVE' | 'DISPATCHED' | 'MONITORING' | 'RESOLVED';
  reportedBy: string;
  notes: string;
  coords: string;
  imageUrl?: string;
  offlineSynced?: boolean;
}

export interface SarUnit {
  id: string;
  name: string;
  type: 'NDRF Battalion' | 'SDRF Quick Response' | 'BRO Task Force' | 'Heavy Excavator Crew' | 'Drone Recon Unit';
  currentLocation: string;
  assignedSector: string;
  personnelCount: number;
  status: 'On-Site Operational' | 'En Route' | 'Staged / Ready' | 'Assisting Evacuation';
  contactFrequency: string;
}

export type AlertTier = 'GREEN' | 'YELLOW' | 'AMBER' | 'RED';

export type WeatherFreshnessStatus = 'FRESH' | 'DATA_STALE' | 'WEATHER_UNAVAILABLE';

export type ShapDirection = 'INCREASES_RISK' | 'DECREASES_RISK';

export interface ShapDriver {
  feature: string;
  value: number | null;
  shap_contribution: number;
  direction: ShapDirection;
}

export interface AmberVerificationItem {
  report_id: string;
  corridor_id: string;
  segment_id?: string | null;
  report_type: string;
  description?: string | null;
  photo_urls: string[];
  corroboration_count: number;
  reported_at: string;
  distance_to_segment_m?: number | null;
  verification_status: string;
}

export interface HistoricalReplayMeta {
  replay_id: string;
  event_id: string;
  corridor_id: string;
  segment_id: string;
  event_date: string;
  verification_status: string;
  frame_count: number;
  coverage_pct: number;
}

export interface HistoricalReplayFrame {
  replay_id: string;
  timestamp: string;
  corridor_id: string;
  segment_id: string;
  event_id: string;
  raw_probability: number | null;
  calibrated_probability: number | null;
  alert_tier: AlertTier;
  previous_alert_tier: AlertTier;
  transition_reason: string | null;
  weather_status: WeatherFreshnessStatus;
  weather_data_age_minutes: number | null;
  analysis_mode?: string;
  rain_1h: number | null;
  rain_3h: number | null;
  rain_24h: number | null;
  api_7d: number | null;
  api_30d: number | null;
  shap_drivers: ShapDriver[];
  model_version: string;
  calibration_version: string;
  data_coverage: number;
}

export interface HistoricalReplayResponse {
  replay_id: string;
  event: {
    event_id: string;
    event_date: string;
    event_timestamp_utc?: string;
    event_time_precision: string;
    corridor_id: string;
    segment_id: string;
    verification_status: string;
    notes?: string;
  };
  coverage_pct: number;
  pagination: {
    offset: number;
    limit: number;
    total_frames: number;
  };
  frames: HistoricalReplayFrame[];
}

export interface HistoricalEventResult {
  event_id: string;
  verification_status: string;
  corridor_id: string;
  segment_id: string;
  event_timestamp_utc: string;
  event_time_precision: string;
  first_yellow_timestamp: string | null;
  first_red_timestamp: string | null;
  first_amber_timestamp: string | null;
  yellow_lead_time_hours: number | null;
  red_lead_time_hours: number | null;
  data_coverage_pct: number;
  weather_freshness: string;
  shap_top3_drivers: ShapDriver[];
}

export interface BacktestReport {
  report_version: string;
  generated_at: string;
  model_version: string;
  calibration_version: string;
  replays: HistoricalReplayMeta[];
  event_results: HistoricalEventResult[];
  aggregate_metrics: {
    total_events_evaluated: number;
    total_replay_frames: number;
    yellow_detections: number;
    red_detections: number;
  };
  false_alarm_definition: {
    unit: string;
    eligible_non_event_segment_days: number;
    false_positive_segment_days: number;
    false_alarm_rate: number | null;
    note: string;
  };
  blocked_conditions: string[];
  limitations: string[];
  verification_status: 'VERIFIED' | 'PARTIAL' | 'BLOCKED';
}

export interface LiveCorridorFeatureProperties {
  segment_id: string;
  corridor_id: string;
  chainage_km: number;
  centroid_lat: number;
  centroid_lon: number;
  alert_tier: AlertTier;
  calibrated_probability: number;
  rain_1h_mm: number;
  rain_3h_mm: number;
  rain_24h_mm: number;
  api_7d_mm: number;
  soil_moisture_0_7cm: number | null;
  upslope_slope_p90: number;
  upslope_twi_p90: number;
  weather_provenance: string;
  weather_status: string;
  is_stale: boolean;
  observation_time_utc: string;
}

export interface LiveCorridorFeature {
  type: 'Feature';
  geometry: {
    type: 'LineString';
    coordinates: [number, number][];
  };
  properties: LiveCorridorFeatureProperties;
}

export interface LiveHazardZone {
  segment_id: string;
  corridor_id: string;
  alert_tier: AlertTier;
  probability: number;
  lat: number;
  lon: number;
  radius_m: number;
}

export interface LiveCorridorGeoJSON {
  type: 'FeatureCollection';
  metadata: {
    generated_at_utc: string;
    weather_generated_at_utc: string;
    weather_provenance: string;
    weather_status: string;
    is_stale: boolean;
    total_segments: number;
    corridor_counts: Record<string, number>;
    tier_counts: Record<AlertTier, number>;
    evaluation_latency_ms: number;
    model_version: string;
  };
  hazard_zones: LiveHazardZone[];
  features: LiveCorridorFeature[];
}

export interface LiveWeatherCorridor {
  corridor_id: string;
  anchor_lat: number;
  anchor_lon: number;
  observation_time_utc: string;
  rain_1h_mm: number | null;
  rain_3h_mm: number | null;
  rain_24h_mm: number | null;
  api_7d_mm: number | null;
  api_30d_mm: number | null;
  soil_moisture_0_7cm: number | null;
  provenance: string;
  qc_status: string;
  freshness_minutes: number | null;
  is_stale: boolean;
}

export interface LiveWeatherResponse {
  generated_at_utc: string;
  active_provenance: string;
  is_stale: boolean;
  corridors: Record<string, LiveWeatherCorridor>;
  sources: {
    source_id: string;
    provenance: string;
    status: string;
    freshness_minutes: number | null;
    last_success_utc: string | null;
    last_attempt_utc: string | null;
    error_message: string | null;
    station_or_grid_count: number;
  }[];
}

export interface SafePathResponse {
  route_status: 'SAFE_ROUTE_FOUND' | 'NO_SAFE_ROUTE';
  routing_engine?: string;
  reason?: string;
  origin_snap_m?: number;
  destination_snap_m?: number;
  distance_km?: number;
  estimated_duration_minutes?: number;
  max_encountered_tier?: AlertTier;
  blocked_red_segments: number;
  amber_segments_penalized?: number;
  yellow_segments_penalized?: number;
  segment_count?: number;
  segment_ids: string[];
  geometry: {
    type: 'LineString';
    coordinates: [number, number][];
  } | null;
}

export interface LiveCitizenReport {
  report_id: string;
  canonical_report_id: string;
  observation_type: string;
  latitude: number;
  longitude: number;
  status: string;
  corroboration_count: number;
  segment_id: string | null;
  corridor_id: string | null;
  created_at: string;
}

export interface LiveGeoJSONSegmentProperties {
  segment_id: string;
  corridor_id: string;
  chainage_km: number;
  centroid_lat: number;
  centroid_lon: number;
  alert_tier: AlertTier;
  calibrated_probability: number;
  rain_1h_mm: number;
  rain_3h_mm: number;
  rain_24h_mm: number;
  api_7d_mm: number;
  soil_moisture_0_7cm: number | null;
  upslope_slope_p90: number;
  upslope_twi_p90: number;
  weather_provenance: string;
  weather_status: string;
  is_stale: boolean;
  observation_time_utc: string;
}

export interface LiveGeoJSONFeature {
  type: 'Feature';
  geometry: {
    type: 'LineString';
    coordinates: [number, number][];
  };
  properties: LiveGeoJSONSegmentProperties;
}

export interface LiveHazardZone {
  segment_id: string;
  corridor_id: string;
  alert_tier: AlertTier;
  probability: number;
  lat: number;
  lon: number;
  radius_m: number;
}

export interface LiveCorridorGeoJSONResponse {
  type: 'FeatureCollection';
  metadata: {
    generated_at_utc: string;
    weather_generated_at_utc: string;
    weather_provenance: string;
    weather_status: string;
    is_stale: boolean;
    total_segments: number;
    corridor_counts: Record<string, number>;
    tier_counts: Record<AlertTier, number>;
    evaluation_latency_ms: number;
    model_version: string;
  };
  hazard_zones: LiveHazardZone[];
  features: LiveGeoJSONFeature[];
}

export interface LiveWeatherSourceHealth {
  source_id: string;
  provenance: string;
  status: string;
  freshness_minutes: number | null;
  last_success_utc: string | null;
  last_attempt_utc: string | null;
  error_message: string | null;
  station_or_grid_count: number;
}

export interface LiveCorridorWeatherSummary {
  corridor_id: string;
  anchor_lat: number;
  anchor_lon: number;
  observation_time_utc: string;
  rain_1h_mm: number | null;
  rain_3h_mm: number | null;
  rain_24h_mm: number | null;
  api_7d_mm: number | null;
  api_30d_mm: number | null;
  soil_moisture_0_7cm: number | null;
  provenance: string;
  qc_status: string;
  freshness_minutes: number | null;
  is_stale: boolean;
}

export interface LiveWeatherResponse {
  generated_at_utc: string;
  active_provenance: string;
  is_stale: boolean;
  corridors: Record<string, LiveCorridorWeatherSummary>;
  sources: LiveWeatherSourceHealth[];
}

export interface SafePathResponse {
  route_status: 'SAFE_ROUTE_FOUND' | 'NO_SAFE_ROUTE';
  routing_engine?: string;
  reason?: string;
  origin_snap_m?: number;
  destination_snap_m?: number;
  distance_km?: number;
  estimated_duration_minutes?: number;
  max_encountered_tier?: AlertTier;
  blocked_red_segments: number;
  amber_segments_penalized?: number;
  yellow_segments_penalized?: number;
  segment_count?: number;
  segment_ids: string[];
  geometry: {
    type: 'LineString';
    coordinates: [number, number][];
  } | null;
}

export interface LiveCitizenReport {
  report_id: string;
  canonical_report_id: string;
  observation_type: string;
  latitude: number;
  longitude: number;
  status: string;
  corroboration_count: number;
  segment_id: string | null;
  corridor_id: string | null;
  created_at: string;
}
