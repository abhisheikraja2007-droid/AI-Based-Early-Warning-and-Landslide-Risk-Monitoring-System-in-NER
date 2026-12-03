import React, { useEffect, useState } from 'react';
import { api } from '../services/api';
import {
  BacktestReport,
  HistoricalReplayFrame,
  HistoricalReplayMeta,
  HistoricalReplayResponse,
} from '../types/telemetry';
import { ShapDriverCards } from './ShapDriverCards';
import { WeatherFreshnessBanner } from './WeatherFreshnessBanner';

export const HistoricalReplayModule: React.FC = () => {
  const [replays, setReplays] = useState<HistoricalReplayMeta[]>([]);
  const [selectedReplayId, setSelectedReplayId] = useState<string>('');
  const [replayData, setReplayData] = useState<HistoricalReplayResponse | null>(null);
  const [backtestReport, setBacktestReport] = useState<BacktestReport | null>(null);
  const [frameIndex, setFrameIndex] = useState<number>(0);
  const [loading, setLoading] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const ctrl = new AbortController();
    Promise.all([
      api.getHistoricalReplays(ctrl.signal),
      api.getBacktestReport(ctrl.signal),
    ])
      .then(([listRes, repRes]) => {
        setReplays(listRes.replays || []);
        setBacktestReport(repRes);
        if (listRes.replays && listRes.replays.length > 0) {
          setSelectedReplayId(listRes.replays[0].replay_id);
        }
      })
      .catch((e) => {
        if (e.name !== 'AbortError') {
          setError(e instanceof Error ? e.message : 'Failed to load historical replays.');
        }
      });
    return () => ctrl.abort();
  }, []);

  useEffect(() => {
    if (!selectedReplayId) return;
    const ctrl = new AbortController();
    setLoading(true);
    setError(null);
    api
      .getHistoricalReplay(selectedReplayId, 0, 50, ctrl.signal)
      .then((res) => {
        setReplayData(res);
        setFrameIndex(0);
      })
      .catch((e) => {
        if (e.name !== 'AbortError') {
          setError(e instanceof Error ? e.message : 'Failed to load replay frames.');
        }
      })
      .finally(() => setLoading(false));
    return () => ctrl.abort();
  }, [selectedReplayId]);

  const frames: HistoricalReplayFrame[] = replayData?.frames || [];
  const activeFrame: HistoricalReplayFrame | null = frames[frameIndex] || null;
  const eventResult = backtestReport?.event_results.find(
    (e) => e.event_id === replayData?.event?.event_id
  );

  return (
    <div className="flex flex-col gap-4">
      <div className="p-4 bg-[#171f32] border-2 border-[#06B6D4]/50 rounded-xl flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3">
        <div>
          <span className="px-2 py-0.5 rounded bg-[#06B6D4]/20 text-[#4cd7f6] font-mono text-[10px] font-bold uppercase">
            HISTORICAL BACKTEST MODE — ISOLATED FROM LIVE OPERATIONAL STATE
          </span>
          <h2 className="font-headline text-lg font-bold text-[#dae2fc] mt-1">
            2025 Monsoon Historical Backtest Replay
          </h2>
        </div>
        <select
          value={selectedReplayId}
          onChange={(e) => setSelectedReplayId(e.target.value)}
          className="px-3 py-2 bg-[#0B0F17] border border-[#374151] rounded-lg text-xs font-mono text-[#dae2fc]"
        >
          {replays.map((r) => (
            <option key={r.replay_id} value={r.replay_id}>
              {r.event_id} ({r.event_date}) — {r.corridor_id} [{r.verification_status}]
            </option>
          ))}
        </select>
      </div>

      {error && (
        <div className="p-3 bg-[#ef4444]/15 border border-[#ef4444]/40 rounded-lg text-xs font-mono text-[#fca5a5]">
          {error}
        </div>
      )}

      {loading && (
        <div className="p-4 bg-[#111827] border border-[#222a3d] rounded-xl text-xs font-mono text-[#4cd7f6]">
          Loading replay frames...
        </div>
      )}

      {activeFrame && (
        <>
          <WeatherFreshnessBanner
            status={activeFrame.weather_status}
            source="IMD 0.25° Daily NetCDF (Retrospective)"
            ageMinutes={activeFrame.weather_data_age_minutes}
            lastValidTimestamp={activeFrame.timestamp}
            missingDetails="Sub-daily IMERG/GSMaP, SMAP, and Phase 1 DEM/SAR are BLOCKED_MISSING (preserved as NaN)."
          />

          <div className="p-4 bg-[#111827] border border-[#222a3d] rounded-xl flex flex-col gap-3">
            <div className="flex flex-wrap items-center justify-between gap-2 text-xs font-mono">
              <span className="text-[#4cd7f6] font-bold">
                Frame {frameIndex + 1} / {frames.length} — {activeFrame.timestamp}
              </span>
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  disabled={frameIndex <= 0}
                  onClick={() => setFrameIndex((i) => Math.max(0, i - 1))}
                  className="px-2.5 py-1 bg-[#1f2937] text-[#dae2fc] rounded disabled:opacity-40"
                >
                  Prev
                </button>
                <button
                  type="button"
                  disabled={frameIndex >= frames.length - 1}
                  onClick={() => setFrameIndex((i) => Math.min(frames.length - 1, i + 1))}
                  className="px-2.5 py-1 bg-[#1f2937] text-[#dae2fc] rounded disabled:opacity-40"
                >
                  Next
                </button>
              </div>
            </div>

            <input
              type="range"
              min={0}
              max={Math.max(0, frames.length - 1)}
              value={frameIndex}
              onChange={(e) => setFrameIndex(Number(e.target.value))}
              className="w-full accent-[#06B6D4]"
            />

            <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 text-xs font-mono">
              <div className="p-2.5 bg-[#0B0F17] rounded border border-[#222a3d]">
                <div className="text-[#869397] text-[10px]">Alert Tier</div>
                <div className="text-base font-bold text-[#fde047]">{activeFrame.alert_tier}</div>
              </div>
              <div className="p-2.5 bg-[#0B0F17] rounded border border-[#222a3d]">
                <div className="text-[#869397] text-[10px]">Calibrated Prob</div>
                <div className="text-base font-bold text-[#dae2fc]">
                  {activeFrame.calibrated_probability !== null
                    ? activeFrame.calibrated_probability.toFixed(4)
                    : 'Unavailable'}
                </div>
              </div>
              <div className="p-2.5 bg-[#0B0F17] rounded border border-[#222a3d]">
                <div className="text-[#869397] text-[10px]">Rain 24h / API 7d</div>
                <div className="text-base font-bold text-[#4cd7f6]">
                  {activeFrame.rain_24h !== null ? `${activeFrame.rain_24h.toFixed(1)} mm` : 'Missing'} /{' '}
                  {activeFrame.api_7d !== null ? `${activeFrame.api_7d.toFixed(1)}` : 'Missing'}
                </div>
              </div>
              <div className="p-2.5 bg-[#0B0F17] rounded border border-[#222a3d]">
                <div className="text-[#869397] text-[10px]">Data Coverage</div>
                <div className="text-base font-bold text-[#14b8a6]">
                  {(activeFrame.data_coverage * 100).toFixed(0)}%
                </div>
              </div>
            </div>

            {eventResult && (
              <div className="p-3 bg-[#0B0F17] border border-[#222a3d] rounded-lg text-xs font-mono text-[#9ca3af]">
                Event {eventResult.event_id} ({eventResult.event_time_precision}) — YELLOW Lead Time:{' '}
                <span className="text-[#fde047] font-bold">
                  {eventResult.yellow_lead_time_hours !== null ? `${eventResult.yellow_lead_time_hours} h` : 'None'}
                </span>{' '}
                | RED Lead Time:{' '}
                <span className="text-[#fca5a5] font-bold">
                  {eventResult.red_lead_time_hours !== null ? `${eventResult.red_lead_time_hours} h` : 'None'}
                </span>
              </div>
            )}

            <ShapDriverCards drivers={activeFrame.shap_drivers} />
          </div>
        </>
      )}
    </div>
  );
};
