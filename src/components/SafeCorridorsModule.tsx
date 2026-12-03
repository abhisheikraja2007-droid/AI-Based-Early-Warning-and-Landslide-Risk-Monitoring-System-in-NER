import React, { useEffect, useState } from 'react';
import { api } from '../services/api';
import { SafePathResponse } from '../types/telemetry';
import { soundFx } from '../utils/audioAlert';

interface CorridorPreset {
  id: string;
  label: string;
  originName: string;
  destName: string;
  originLat: number;
  originLon: number;
  destLat: number;
  destLon: number;
}

const CORRIDOR_PRESETS: CorridorPreset[] = [
  {
    id: 'nh37-full',
    label: 'NH-37: Jiribam → Imphal',
    originName: 'Jiribam Sector',
    destName: 'Imphal Sector',
    originLat: 24.8005,
    originLon: 93.1205,
    destLat: 24.817,
    destLon: 93.9368,
  },
  {
    id: 'nh37-noney',
    label: 'NH-37: Noney → Imphal',
    originName: 'Noney / Tupul',
    destName: 'Imphal Safe Hub',
    originLat: 24.855,
    originLon: 93.697,
    destLat: 24.817,
    destLon: 93.9368,
  },
  {
    id: 'nh2-full',
    label: 'NH-2: Kohima → Imphal',
    originName: 'Kohima Sector',
    destName: 'Imphal Sector',
    originLat: 25.6751,
    originLon: 94.1086,
    destLat: 24.817,
    destLon: 93.9368,
  },
];

export const SafeCorridorsModule: React.FC = () => {
  const [selectedPreset, setSelectedPreset] = useState<CorridorPreset>(CORRIDOR_PRESETS[0]);
  const [avoidAmber, setAvoidAmber] = useState<boolean>(false);
  const [safePath, setSafePath] = useState<SafePathResponse | null>(null);
  const [loading, setLoading] = useState<boolean>(true);
  const [error, setError] = useState<string | null>(null);

  const computeRoute = async (preset: CorridorPreset, excludeAmber: boolean) => {
    setLoading(true);
    setError(null);
    try {
      const res = await api.getSafePath(
        preset.originLat,
        preset.originLon,
        preset.destLat,
        preset.destLon,
        excludeAmber
      );
      setSafePath(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Road-graph routing service unavailable');
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    computeRoute(selectedPreset, avoidAmber);
  }, [selectedPreset, avoidAmber]);

  return (
    <div className="flex flex-col gap-4 w-full text-slate-100">
      <div className="bg-[#0B0F17] p-4 rounded-xl border border-slate-800 flex flex-wrap items-center justify-between gap-3 shadow-lg">
        <div className="flex flex-col">
          <div className="flex items-center gap-2">
            <span className="font-mono text-xs text-cyan-400 uppercase tracking-wider font-semibold">
              // ROAD-GRAPH SAFE CORRIDOR ROUTING
            </span>
            <span className="px-2 py-0.5 rounded bg-teal-500/20 text-teal-300 font-mono text-[10px] font-bold">
              NETWORKX 1,878-SEGMENT GRAPH
            </span>
          </div>
          <span className="text-xl font-bold text-slate-100">
            Live Hazard-Aware Evacuation & Logistics Routing
          </span>
        </div>

        <div className="flex items-center gap-2">
          <label className="flex items-center gap-2 text-xs font-mono text-slate-300 bg-[#111827] px-3 py-2 rounded-lg border border-slate-700 cursor-pointer">
            <input
              type="checkbox"
              checked={avoidAmber}
              onChange={(e) => {
                soundFx.playRadarPing();
                setAvoidAmber(e.target.checked);
              }}
              className="accent-cyan-400"
            />
            Exclude AMBER Segments
          </label>
          <button
            type="button"
            onClick={() => {
              soundFx.playRadarPing();
              computeRoute(selectedPreset, avoidAmber);
            }}
            className="px-3.5 py-2 rounded-lg bg-cyan-500 hover:bg-cyan-400 text-slate-950 font-mono text-xs font-bold uppercase cursor-pointer"
          >
            Recompute Graph Path
          </button>
        </div>
      </div>

      <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
        {CORRIDOR_PRESETS.map((preset) => {
          const active = preset.id === selectedPreset.id;
          return (
            <button
              key={preset.id}
              type="button"
              onClick={() => {
                soundFx.playRadarPing();
                setSelectedPreset(preset);
              }}
              className={`p-4 rounded-xl border text-left transition-all cursor-pointer ${
                active
                  ? 'bg-[#111827] border-cyan-400 shadow-[0_0_15px_rgba(6,182,212,0.2)]'
                  : 'bg-[#0B0F17] border-slate-800 hover:border-slate-700'
              }`}
            >
              <div className="font-mono text-xs text-cyan-400">{preset.label}</div>
              <div className="text-sm font-semibold text-slate-200 mt-1">
                {preset.originName} → {preset.destName}
              </div>
            </button>
          );
        })}
      </div>

      {error && (
        <div className="bg-red-950/60 border border-red-500/50 text-red-200 p-4 rounded-xl font-mono text-xs">
          ROUTING UNAVAILABLE: {error}
        </div>
      )}

      {loading ? (
        <div className="bg-[#111827] border border-slate-800 p-6 rounded-xl font-mono text-xs text-cyan-400">
          Computing shortest safe path on EPSG:32646 road graph...
        </div>
      ) : safePath ? (
        <div className="bg-[#111827] border border-slate-800 p-5 rounded-xl flex flex-col gap-4">
          <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-800 pb-3">
            <div>
              <div className="font-mono text-xs text-slate-400">ROUTE STATUS</div>
              <div
                className={`text-lg font-bold font-mono ${
                  safePath.route_status === 'SAFE_ROUTE_FOUND' ? 'text-teal-400' : 'text-red-400'
                }`}
              >
                {safePath.route_status}
              </div>
            </div>
            <div className="flex flex-wrap gap-4 font-mono text-xs">
              <div>
                <span className="text-slate-400">Distance: </span>
                <span className="text-cyan-300 font-bold">{safePath.distance_km ?? 0} km</span>
              </div>
              <div>
                <span className="text-slate-400">Est. Transit: </span>
                <span className="text-cyan-300 font-bold">{safePath.estimated_duration_minutes ?? 0} min</span>
              </div>
              <div>
                <span className="text-slate-400">Max Tier: </span>
                <span className="text-yellow-400 font-bold">{safePath.max_encountered_tier ?? 'N/A'}</span>
              </div>
              <div>
                <span className="text-slate-400">RED Blocked: </span>
                <span className="text-red-400 font-bold">{safePath.blocked_red_segments}</span>
              </div>
            </div>
          </div>

          {safePath.reason ? (
            <div className="bg-red-950/40 border border-red-500/40 p-3 rounded-lg font-mono text-xs text-red-200">
              {safePath.reason}
            </div>
          ) : (
            <div className="grid grid-cols-1 md:grid-cols-3 gap-3 font-mono text-xs">
              <div className="bg-[#0B0F17] p-3 rounded-lg border border-slate-800">
                <div className="text-slate-400">Routing Engine</div>
                <div className="text-slate-100 mt-1">{safePath.routing_engine}</div>
              </div>
              <div className="bg-[#0B0F17] p-3 rounded-lg border border-slate-800">
                <div className="text-slate-400">Traversed Corridor Segments</div>
                <div className="text-teal-300 mt-1">{safePath.segment_count ?? 0} segments</div>
              </div>
              <div className="bg-[#0B0F17] p-3 rounded-lg border border-slate-800">
                <div className="text-slate-400">Penalized Tiers</div>
                <div className="text-yellow-300 mt-1">
                  AMBER: {safePath.amber_segments_penalized ?? 0} | YELLOW: {safePath.yellow_segments_penalized ?? 0}
                </div>
              </div>
            </div>
          )}
        </div>
      ) : null}
    </div>
  );
};
