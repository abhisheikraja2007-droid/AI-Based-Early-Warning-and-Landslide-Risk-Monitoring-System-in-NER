import React, { useEffect, useState } from 'react';
import { api } from '../services/api';
import { LiveCitizenReport } from '../types/telemetry';
import { soundFx } from '../utils/audioAlert';

interface DispatchModuleProps {
  onBroadcastSMS: () => void;
  onOpenReportModal: () => void;
}

export const DispatchModule: React.FC<DispatchModuleProps> = ({
  onBroadcastSMS,
  onOpenReportModal,
}) => {
  const [reports, setReports] = useState<LiveCitizenReport[]>([]);
  const [storageBackend, setStorageBackend] = useState<string>('SQLite');
  const [selectedReport, setSelectedReport] = useState<LiveCitizenReport | null>(null);
  const [loading, setLoading] = useState<boolean>(true);
  const [error, setError] = useState<string | null>(null);

  const loadReports = async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await api.getLiveCitizenReports(100);
      setReports(res.reports || []);
      setStorageBackend(res.storage_backend || 'SQLite');
      if (res.reports && res.reports.length > 0) {
        setSelectedReport(res.reports[0]);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to load persisted citizen reports');
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    loadReports();
  }, []);

  return (
    <div className="flex flex-col gap-4 w-full text-slate-100">
      <div className="bg-[#0B0F17] p-4 rounded-xl border border-slate-800 flex flex-wrap items-center justify-between gap-3 shadow-lg">
        <div className="flex flex-col">
          <div className="flex items-center gap-2">
            <span className="font-mono text-xs text-cyan-400 uppercase tracking-wider font-semibold">
              // LIVE DISPATCH & PERSISTED CITIZEN REPORTS
            </span>
            <span className="px-2 py-0.5 rounded bg-teal-500/20 text-teal-300 font-mono text-[10px] font-bold">
              STORE: {storageBackend}
            </span>
          </div>
          <span className="text-xl font-bold text-slate-100">
            Field-Engineer Verification & Incident Command
          </span>
        </div>

        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={() => {
              soundFx.playRadarPing();
              loadReports();
            }}
            className="px-3 py-2 rounded-lg bg-[#111827] hover:bg-slate-800 border border-slate-700 text-cyan-300 font-mono text-xs font-bold uppercase cursor-pointer"
          >
            Refresh Reports
          </button>
          <button
            type="button"
            onClick={onOpenReportModal}
            className="px-3 py-2 rounded-lg bg-yellow-500 hover:bg-yellow-400 text-slate-950 font-mono text-xs font-bold uppercase cursor-pointer"
          >
            Submit Citizen Report
          </button>
          <button
            type="button"
            onClick={onBroadcastSMS}
            className="px-3 py-2 rounded-lg bg-cyan-500 hover:bg-cyan-400 text-slate-950 font-mono text-xs font-bold uppercase cursor-pointer"
          >
            Trigger SMS Broadcast
          </button>
        </div>
      </div>

      {error && (
        <div className="bg-red-950/60 border border-red-500/50 text-red-200 p-4 rounded-xl font-mono text-xs">
          PERSISTENCE ERROR: {error}
        </div>
      )}

      {loading ? (
        <div className="bg-[#111827] border border-slate-800 p-6 rounded-xl font-mono text-xs text-cyan-400">
          Loading persisted citizen observations...
        </div>
      ) : reports.length === 0 ? (
        <div className="bg-[#111827] border border-slate-800 p-6 rounded-xl flex flex-col gap-2">
          <div className="font-mono text-sm text-yellow-400 font-bold">
            NO PERSISTED CITIZEN REPORTS IN STORE
          </div>
          <p className="text-xs font-mono text-slate-400">
            Mock incident feeds have been removed. Submit a new observation to test live EPSG:32646 deduplication and field-engineer verification.
          </p>
        </div>
      ) : (
        <div className="grid grid-cols-1 lg:grid-cols-3 gap-4">
          <div className="lg:col-span-2 bg-[#111827] border border-slate-800 rounded-xl p-4 flex flex-col gap-2">
            {reports.map((r) => {
              const active = selectedReport?.report_id === r.report_id;
              return (
                <button
                  key={r.report_id}
                  type="button"
                  onClick={() => setSelectedReport(r)}
                  className={`p-3 rounded-lg border text-left font-mono text-xs transition-all cursor-pointer ${
                    active
                      ? 'bg-[#0B0F17] border-cyan-400'
                      : 'bg-[#0B0F17]/60 border-slate-800 hover:border-slate-700'
                  }`}
                >
                  <div className="flex items-center justify-between">
                    <span className="text-cyan-300 font-bold">{r.observation_type}</span>
                    <span
                      className={`px-2 py-0.5 rounded text-[10px] font-bold ${
                        r.status === 'VERIFIED'
                          ? 'bg-red-500/20 text-red-300'
                          : r.status === 'DISMISSED'
                          ? 'bg-slate-700 text-slate-300'
                          : 'bg-yellow-500/20 text-yellow-300'
                      }`}
                    >
                      {r.status}
                    </span>
                  </div>
                  <div className="text-slate-400 mt-1">
                    ID: {r.report_id} | Segment: {r.segment_id || 'Unassigned'} | Corroborations: {r.corroboration_count}
                  </div>
                </button>
              );
            })}
          </div>

          <div className="bg-[#111827] border border-slate-800 rounded-xl p-4 font-mono text-xs">
            {selectedReport ? (
              <div className="flex flex-col gap-2">
                <div className="text-cyan-400 font-bold uppercase">Selected Report Details</div>
                <div>Report ID: {selectedReport.report_id}</div>
                <div>Canonical ID: {selectedReport.canonical_report_id}</div>
                <div>Type: {selectedReport.observation_type}</div>
                <div>Status: {selectedReport.status}</div>
                <div>
                  Coords: {selectedReport.latitude.toFixed(5)}°N, {selectedReport.longitude.toFixed(5)}°E
                </div>
                <div>Corridor: {selectedReport.corridor_id || 'N/A'}</div>
                <div>Segment: {selectedReport.segment_id || 'N/A'}</div>
                <div>Created: {selectedReport.created_at}</div>
              </div>
            ) : null}
          </div>
        </div>
      )}
    </div>
  );
};
