import React, { useEffect, useState } from 'react';
import { api } from '../services/api';
import { LiveWeatherResponse } from '../types/telemetry';
import { soundFx } from '../utils/audioAlert';

export const SensorArrayModule: React.FC = () => {
  const [weather, setWeather] = useState<LiveWeatherResponse | null>(null);
  const [loading, setLoading] = useState<boolean>(true);
  const [error, setError] = useState<string | null>(null);

  const fetchWeather = async (forceRefresh: boolean = false) => {
    setLoading(true);
    setError(null);
    try {
      const res = await api.getLiveWeather(forceRefresh);
      setWeather(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Live weather telemetry unavailable');
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    fetchWeather(false);
  }, []);

  return (
    <div className="flex flex-col gap-4 w-full text-slate-100">
      <div className="bg-[#0B0F17] p-4 rounded-xl border border-slate-800 flex flex-wrap items-center justify-between gap-3 shadow-lg">
        <div className="flex flex-col">
          <div className="flex items-center gap-2">
            <span className="font-mono text-xs text-cyan-400 uppercase tracking-wider font-semibold">
              // LIVE HYDROMETEOROLOGICAL PROVENANCE MATRIX
            </span>
            {weather && (
              <span
                className={`px-2 py-0.5 rounded font-mono text-[10px] font-bold ${
                  weather.is_stale
                    ? 'bg-yellow-500/20 text-yellow-300'
                    : 'bg-teal-500/20 text-teal-300'
                }`}
              >
                {weather.active_provenance}
              </span>
            )}
          </div>
          <span className="text-xl font-bold text-slate-100">
            Weather Ingestion Sources, QC Freshness & Soil Moisture Anchors
          </span>
        </div>

        <button
          type="button"
          onClick={() => {
            soundFx.playRadarPing();
            fetchWeather(true);
          }}
          className="px-3.5 py-2 rounded-lg bg-cyan-500 hover:bg-cyan-400 text-slate-950 font-mono text-xs font-bold uppercase cursor-pointer"
        >
          Poll Live Weather Now
        </button>
      </div>

      {error && (
        <div className="bg-red-950/60 border border-red-500/50 text-red-200 p-4 rounded-xl font-mono text-xs">
          WEATHER POLLER ERROR: {error}
        </div>
      )}

      {loading && !weather ? (
        <div className="bg-[#111827] border border-slate-800 p-6 rounded-xl font-mono text-xs text-cyan-400">
          Loading live weather provenance status...
        </div>
      ) : weather ? (
        <>
          <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
            {weather.sources.map((src) => (
              <div
                key={src.source_id}
                className="bg-[#111827] border border-slate-800 p-4 rounded-xl font-mono text-xs flex flex-col gap-1.5"
              >
                <div className="flex items-center justify-between">
                  <span className="text-cyan-300 font-bold">{src.source_id}</span>
                  <span
                    className={`px-2 py-0.5 rounded text-[10px] font-bold ${
                      src.status === 'ACTIVE'
                        ? 'bg-teal-500/20 text-teal-300'
                        : 'bg-yellow-500/20 text-yellow-300'
                    }`}
                  >
                    {src.status}
                  </span>
                </div>
                <div className="text-slate-400">Provenance: {src.provenance}</div>
                <div className="text-slate-400">
                  Freshness: {src.freshness_minutes !== null ? `${src.freshness_minutes} min` : 'N/A'}
                </div>
                {src.error_message && (
                  <div className="text-yellow-400/90 text-[11px] break-words">{src.error_message}</div>
                )}
              </div>
            ))}
          </div>

          <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
            {Object.values(weather.corridors).map((c) => (
              <div
                key={c.corridor_id}
                className="bg-[#111827] border border-slate-800 p-4 rounded-xl font-mono text-xs flex flex-col gap-2"
              >
                <div className="flex items-center justify-between border-b border-slate-800 pb-2">
                  <span className="text-sm font-bold text-cyan-300">{c.corridor_id}</span>
                  <span className="text-teal-300">{c.provenance}</span>
                </div>
                <div className="grid grid-cols-3 gap-2">
                  <div className="bg-[#0B0F17] p-2.5 rounded border border-slate-800">
                    <div className="text-slate-400">Rain 1h / 3h</div>
                    <div className="text-slate-100 font-bold mt-0.5">
                      {c.rain_1h_mm ?? 'N/A'} / {c.rain_3h_mm ?? 'N/A'} mm
                    </div>
                  </div>
                  <div className="bg-[#0B0F17] p-2.5 rounded border border-slate-800">
                    <div className="text-slate-400">Rain 24h</div>
                    <div className="text-slate-100 font-bold mt-0.5">{c.rain_24h_mm ?? 'N/A'} mm</div>
                  </div>
                  <div className="bg-[#0B0F17] p-2.5 rounded border border-slate-800">
                    <div className="text-slate-400">API 7d / 30d</div>
                    <div className="text-slate-100 font-bold mt-0.5">
                      {c.api_7d_mm ?? 'N/A'} / {c.api_30d_mm ?? 'N/A'} mm
                    </div>
                  </div>
                </div>
                <div className="text-slate-400">
                  Soil Moisture (0–7cm): {c.soil_moisture_0_7cm ?? 'N/A'} | QC: {c.qc_status} | Obs:{' '}
                  {c.observation_time_utc}
                </div>
              </div>
            ))}
          </div>
        </>
      ) : null}
    </div>
  );
};
