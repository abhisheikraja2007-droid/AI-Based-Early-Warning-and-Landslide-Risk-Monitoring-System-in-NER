import React, { useEffect, useMemo, useState } from 'react';
import { useLiveCorridorStream } from '../hooks/useLiveCorridorStream';
import { api } from '../services/api';
import { CorridorSegment, SafePathResponse } from '../types/telemetry';
import { soundFx } from '../utils/audioAlert';
import { LiveSatelliteMap } from './LiveSatelliteMap';

interface CorridorMapModuleProps {
  onOpenReportModal: () => void;
  onNavigateToDetour: () => void;
  onBroadcastSMS: () => void;
  onSelectSegment: (segment: CorridorSegment) => void;
}

export const CorridorMapModule: React.FC<CorridorMapModuleProps> = ({
  onOpenReportModal,
  onNavigateToDetour,
  onBroadcastSMS,
  onSelectSegment,
}) => {
  const {
    geojson,
    weather,
    citizenReports,
    loading,
    error,
    isStale,
    wsConnected,
    lastUpdatedUtc,
    refreshNow,
  } = useLiveCorridorStream(60000);

  const [showPytorchHeatmap, setShowPytorchHeatmap] = useState(true);
  const [showRainfallRadar, setShowRainfallRadar] = useState(true);
  const [showShelters, setShowShelters] = useState(true);
  const [safePath, setSafePath] = useState<SafePathResponse | null>(null);
  const [selectedCorridorFilter, setSelectedCorridorFilter] = useState<string>('ALL');

  useEffect(() => {
    let active = true;
    api
      .getSafePath(24.8005, 93.1205, 24.817, 93.9368, false)
      .then((res) => {
        if (active) setSafePath(res);
      })
      .catch(() => {
        if (active) setSafePath(null);
      });
    return () => {
      active = false;
    };
  }, [geojson?.metadata?.generated_at_utc]);

  const filteredGeojson = useMemo(() => {
    if (!geojson) return null;
    if (selectedCorridorFilter === 'ALL') return geojson;
    return {
      ...geojson,
      features: geojson.features.filter((f) => f.properties.corridor_id === selectedCorridorFilter),
      hazard_zones: geojson.hazard_zones.filter((z) => z.corridor_id === selectedCorridorFilter),
    };
  }, [geojson, selectedCorridorFilter]);

  const topRiskFeatures = useMemo(() => {
    if (!filteredGeojson) return [];
    return [...filteredGeojson.features]
      .sort((a, b) => b.properties.calibrated_probability - a.properties.calibrated_probability)
      .slice(0, 8);
  }, [filteredGeojson]);

  const tierCounts = geojson?.metadata?.tier_counts ?? { GREEN: 0, YELLOW: 0, AMBER: 0, RED: 0 };
  const totalSegments = geojson?.metadata?.total_segments ?? 0;

  return (
    <div className="flex flex-col gap-4 w-full text-slate-100">
      <div className="bg-[#0B0F17] p-4 rounded-xl border border-slate-800 flex flex-wrap items-center justify-between gap-3 shadow-lg">
        <div className="flex flex-col">
          <div className="flex items-center gap-2 flex-wrap">
            <span className="font-mono text-xs text-cyan-400 uppercase tracking-wider font-semibold">
              // LIVE CORRIDOR COMMAND CENTER
            </span>
            <span
              className={`px-2 py-0.5 rounded font-mono text-[10px] font-bold ${
                wsConnected ? 'bg-teal-500/20 text-teal-300' : 'bg-yellow-500/20 text-yellow-300'
              }`}
            >
              {wsConnected ? 'WS STREAM LIVE' : 'HTTP POLLING'}
            </span>
            <span className="px-2 py-0.5 rounded bg-cyan-500/20 text-cyan-300 font-mono text-[10px] font-bold">
              WEATHER: {geojson?.metadata?.weather_provenance ?? weather?.active_provenance ?? 'LOADING'}
            </span>
            {isStale && (
              <span className="px-2 py-0.5 rounded bg-red-500/20 text-red-300 font-mono text-[10px] font-bold">
                STALE / DEGRADED SNAPSHOT
              </span>
            )}
          </div>
          <span className="text-xl font-bold text-slate-100">
            NH-37 & NH-2 Real-Time Susceptibility & Operational Surveillance ({totalSegments} Segments)
          </span>
        </div>

        <div className="flex items-center gap-2 flex-wrap">
          <button
            type="button"
            onClick={() => {
              soundFx.playRadarPing();
              refreshNow();
            }}
            className="px-3 py-2 rounded-lg bg-[#111827] hover:bg-slate-800 border border-slate-700 text-cyan-300 font-mono text-xs font-bold uppercase cursor-pointer"
          >
            Refresh Live
          </button>
          <button
            type="button"
            onClick={onOpenReportModal}
            className="px-3 py-2 rounded-lg bg-yellow-500 hover:bg-yellow-400 text-slate-950 font-mono text-xs font-bold uppercase cursor-pointer"
          >
            Report Hazard
          </button>
          <button
            type="button"
            onClick={onNavigateToDetour}
            className="px-3 py-2 rounded-lg bg-teal-500 hover:bg-teal-400 text-slate-950 font-mono text-xs font-bold uppercase cursor-pointer"
          >
            Safe Routing
          </button>
          <button
            type="button"
            onClick={onBroadcastSMS}
            className="px-3 py-2 rounded-lg bg-cyan-500 hover:bg-cyan-400 text-slate-950 font-mono text-xs font-bold uppercase cursor-pointer"
          >
            SMS Alert
          </button>
        </div>
      </div>

      {error && (
        <div className="bg-red-950/70 border border-red-500/60 text-red-200 p-3 rounded-xl font-mono text-xs">
          LIVE TELEMETRY ERROR: {error} — No fabricated fallback telemetry is displayed.
        </div>
      )}

      <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-6 gap-2.5 font-mono">
        <div className="bg-[#111827] p-3 rounded-xl border border-slate-800">
          <div className="text-[10px] text-slate-400">GREEN SEGMENTS</div>
          <div className="text-lg font-bold text-teal-400">{tierCounts.GREEN}</div>
        </div>
        <div className="bg-[#111827] p-3 rounded-xl border border-slate-800">
          <div className="text-[10px] text-slate-400">YELLOW ADVISORY</div>
          <div className="text-lg font-bold text-yellow-400">{tierCounts.YELLOW}</div>
        </div>
        <div className="bg-[#111827] p-3 rounded-xl border border-slate-800">
          <div className="text-[10px] text-slate-400">AMBER WARNING</div>
          <div className="text-lg font-bold text-orange-400">{tierCounts.AMBER}</div>
        </div>
        <div className="bg-[#111827] p-3 rounded-xl border border-slate-800">
          <div className="text-[10px] text-slate-400">RED EVACUATION</div>
          <div className="text-lg font-bold text-red-400">{tierCounts.RED}</div>
        </div>
        <div className="bg-[#111827] p-3 rounded-xl border border-slate-800">
          <div className="text-[10px] text-slate-400">EVAL LATENCY</div>
          <div className="text-lg font-bold text-cyan-300">
            {geojson?.metadata?.evaluation_latency_ms ?? '—'} ms
          </div>
        </div>
        <div className="bg-[#111827] p-3 rounded-xl border border-slate-800">
          <div className="text-[10px] text-slate-400">CITIZEN REPORTS</div>
          <div className="text-lg font-bold text-cyan-300">{citizenReports.length}</div>
        </div>
      </div>

      <div className="flex flex-wrap items-center justify-between gap-2 bg-[#111827] p-3 rounded-xl border border-slate-800 font-mono text-xs">
        <div className="flex items-center gap-2">
          <span className="text-slate-400">Corridor Filter:</span>
          {['ALL', 'NH37-IMPHAL-JIRIBAM', 'NH2-KOHIMA-IMPHAL'].map((cid) => (
            <button
              key={cid}
              type="button"
              onClick={() => setSelectedCorridorFilter(cid)}
              className={`px-2.5 py-1 rounded cursor-pointer ${
                selectedCorridorFilter === cid
                  ? 'bg-cyan-500 text-slate-950 font-bold'
                  : 'bg-[#0B0F17] text-slate-300 border border-slate-700'
              }`}
            >
              {cid}
            </button>
          ))}
        </div>

        <div className="flex items-center gap-3">
          <label className="flex items-center gap-1.5 cursor-pointer">
            <input
              type="checkbox"
              checked={showPytorchHeatmap}
              onChange={(e) => setShowPytorchHeatmap(e.target.checked)}
              className="accent-cyan-400"
            />
            Hazard Zones
          </label>
          <label className="flex items-center gap-1.5 cursor-pointer">
            <input
              type="checkbox"
              checked={showRainfallRadar}
              onChange={(e) => setShowRainfallRadar(e.target.checked)}
              className="accent-cyan-400"
            />
            Live Rain Overlay
          </label>
          <label className="flex items-center gap-1.5 cursor-pointer">
            <input
              type="checkbox"
              checked={showShelters}
              onChange={(e) => setShowShelters(e.target.checked)}
              className="accent-cyan-400"
            />
            Citizen Pins
          </label>
        </div>
      </div>

      <div className="grid grid-cols-1 xl:grid-cols-3 gap-4">
        <div className="xl:col-span-2">
          {loading && !geojson ? (
            <div className="h-155 rounded-xl border border-slate-800 bg-[#0B0F17] flex items-center justify-center font-mono text-xs text-cyan-400">
              Loading 1,878 live EPSG:4326 corridor segments...
            </div>
          ) : (
            <LiveSatelliteMap
              segments={[]}
              selectedSegmentId={0}
              onSelectSegment={onSelectSegment}
              liveGeojson={filteredGeojson}
              citizenReports={citizenReports}
              safePath={safePath}
              showPytorchHeatmap={showPytorchHeatmap}
              showRainfallRadar={showRainfallRadar}
              showShelters={showShelters}
              currentStepIndex={0}
            />
          )}
        </div>

        <div className="bg-[#111827] border border-slate-800 rounded-xl p-4 flex flex-col gap-3 font-mono text-xs">
          <div className="flex items-center justify-between border-b border-slate-800 pb-2">
            <span className="text-cyan-400 font-bold uppercase">Highest Risk Segments (Live)</span>
            <span className="text-slate-400 text-[10px]">
              {lastUpdatedUtc ? new Date(lastUpdatedUtc).toLocaleTimeString() : '—'}
            </span>
          </div>
          {topRiskFeatures.map((feat, idx) => {
            const p = feat.properties;
            return (
              <button
                key={p.segment_id}
                type="button"
                onClick={() =>
                  onSelectSegment({
                    id: idx + 1,
                    name: p.segment_id,
                    kmRange: `${p.chainage_km.toFixed(1)}`,
                    startKm: p.chainage_km,
                    endKm: p.chainage_km + 0.1,
                    stabilityScore: Number((1 - p.calibrated_probability).toFixed(3)),
                    status: p.alert_tier === 'RED' || p.alert_tier === 'AMBER' ? 'critical' : p.alert_tier === 'YELLOW' ? 'watch' : 'safe',
                    sectorName: p.corridor_id,
                    elevationMsl: 0,
                    coords: { lat: p.centroid_lat, lng: p.centroid_lon },
                    porePressureKPa: 0,
                    displacementMmDay: 0,
                    rainfall7DayMm: p.api_7d_mm,
                    soilMoisturePct: p.soil_moisture_0_7cm ? Math.round(p.soil_moisture_0_7cm * 100) : 0,
                    slopeAngleDeg: p.upslope_slope_p90,
                    vulnerabilityFactor: p.calibrated_probability,
                    detourAvailable: safePath?.route_status === 'SAFE_ROUTE_FOUND',
                  })
                }
                className="p-2.5 rounded-lg bg-[#0B0F17] border border-slate-800 hover:border-cyan-500/60 text-left flex flex-col gap-1 cursor-pointer"
              >
                <div className="flex items-center justify-between">
                  <span className="text-slate-100 font-bold">{p.segment_id}</span>
                  <span
                    className={`px-1.5 py-0.5 rounded text-[10px] font-bold ${
                      p.alert_tier === 'RED'
                        ? 'bg-red-500/20 text-red-300'
                        : p.alert_tier === 'AMBER'
                        ? 'bg-orange-500/20 text-orange-300'
                        : p.alert_tier === 'YELLOW'
                        ? 'bg-yellow-500/20 text-yellow-300'
                        : 'bg-teal-500/20 text-teal-300'
                    }`}
                  >
                    {p.alert_tier} · {(p.calibrated_probability * 100).toFixed(1)}%
                  </span>
                </div>
                <div className="text-slate-400 text-[11px]">
                  {p.corridor_id} | Slope p90: {p.upslope_slope_p90}° | Rain 24h: {p.rain_24h_mm} mm
                </div>
              </button>
            );
          })}
        </div>
      </div>
    </div>
  );
};
