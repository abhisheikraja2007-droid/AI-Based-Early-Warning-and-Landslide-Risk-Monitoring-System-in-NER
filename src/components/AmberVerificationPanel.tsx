import React, { useEffect, useState } from 'react';
import { api } from '../services/api';
import { AmberVerificationItem } from '../types/telemetry';

export const AmberVerificationPanel: React.FC = () => {
  const [items, setItems] = useState<AmberVerificationItem[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [engineerToken, setEngineerToken] = useState<string>('drishti-eng-token-01');
  const [pendingReportId, setPendingReportId] = useState<string | null>(null);
  const [confirmTarget, setConfirmTarget] = useState<{ reportId: string; action: 'verify' | 'dismiss'; segmentId?: string | null } | null>(null);
  const [lastActionMsg, setLastActionMsg] = useState<string | null>(null);

  const loadReports = async () => {
    setLoading(true);
    setError(null);
    try {
      const raw = await api.getNearbyCitizenReports(25.0, 93.8, 100);
      const mapped: AmberVerificationItem[] = raw.map((r) => ({
        report_id: String(r._id || r.report_id || ''),
        corridor_id: String(r.corridor_id || 'NH37-IMPHAL-JIRIBAM'),
        segment_id: r.segment_id ? String(r.segment_id) : null,
        report_type: String(r.observation_type || 'tension_crack'),
        description: r.notes ? String(r.notes) : null,
        photo_urls: r.photo_url ? [String(r.photo_url)] : [],
        corroboration_count: Number(r.corroboration_count || 1),
        reported_at: String(r.timestamp || ''),
        distance_to_segment_m: typeof r.distance_km === 'number' ? Math.round(r.distance_km * 1000) : null,
        verification_status: String(r.lifecycle_status || 'PENDING_VERIFICATION'),
      }));
      setItems(mapped);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Failed to load citizen reports.');
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    loadReports();
  }, []);

  const executeVerification = async () => {
    if (!confirmTarget || pendingReportId) return;
    setPendingReportId(confirmTarget.reportId);
    setError(null);
    setLastActionMsg(null);
    try {
      const res = await api.verifyCitizenReport(
        confirmTarget.reportId,
        confirmTarget.action,
        engineerToken,
        confirmTarget.segmentId
      );
      setLastActionMsg(
        `Report ${confirmTarget.reportId.slice(0, 8)} -> ${String(res.new_status)} (Alert State: ${String(res.alert_state || 'UNCHANGED')})`
      );
      setConfirmTarget(null);
      await loadReports();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Verification request failed.');
    } finally {
      setPendingReportId(null);
    }
  };

  return (
    <div className="flex flex-col gap-4">
      <div className="p-4 bg-[#111827] border border-[#eab308]/40 rounded-xl flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3">
        <div>
          <h2 className="font-headline text-lg font-bold text-[#fde047]">
            AMBER Human-in-the-Loop Verification Queue
          </h2>
          <p className="text-xs font-mono text-[#9ca3af]">
            Authenticated field-engineer review required before AMBER promotes to RED dispatch.
          </p>
        </div>
        <div className="flex items-center gap-2">
          <input
            type="password"
            value={engineerToken}
            onChange={(e) => setEngineerToken(e.target.value)}
            placeholder="X-Engineer-Token"
            className="px-2.5 py-1.5 bg-[#0B0F17] border border-[#374151] rounded text-xs font-mono text-[#dae2fc]"
          />
          <button
            type="button"
            onClick={loadReports}
            disabled={loading}
            className="px-3 py-1.5 bg-[#06B6D4] text-[#003640] font-mono text-xs font-bold rounded"
          >
            {loading ? 'Refreshing...' : 'Refresh'}
          </button>
        </div>
      </div>

      {error && (
        <div className="p-3 bg-[#ef4444]/15 border border-[#ef4444]/40 rounded-lg text-xs font-mono text-[#fca5a5]">
          {error}
        </div>
      )}
      {lastActionMsg && (
        <div className="p-3 bg-[#14b8a6]/15 border border-[#14b8a6]/40 rounded-lg text-xs font-mono text-[#99f6e4]">
          {lastActionMsg}
        </div>
      )}

      {confirmTarget && (
        <div className="p-4 bg-[#171f32] border border-[#eab308] rounded-xl flex flex-col gap-2 text-xs font-mono">
          <span className="text-[#fde047] font-bold">
            Confirm action: {confirmTarget.action.toUpperCase()} report {confirmTarget.reportId}
          </span>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={executeVerification}
              disabled={pendingReportId !== null}
              className="px-3 py-1.5 bg-[#eab308] text-[#0b1326] font-bold rounded"
            >
              {pendingReportId ? 'Submitting...' : 'Confirm Action'}
            </button>
            <button
              type="button"
              onClick={() => setConfirmTarget(null)}
              disabled={pendingReportId !== null}
              className="px-3 py-1.5 bg-[#1f2937] text-[#dae2fc] rounded"
            >
              Cancel
            </button>
          </div>
        </div>
      )}

      {items.length === 0 && !loading ? (
        <div className="p-6 bg-[#111827] border border-[#222a3d] rounded-xl text-xs font-mono text-[#869397]">
          No citizen hazard reports currently queued in the NER corridor search radius.
        </div>
      ) : (
        <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
          {items.map((item) => (
            <div key={item.report_id} className="p-4 bg-[#111827] border border-[#222a3d] rounded-xl flex flex-col gap-2 text-xs font-mono">
              <div className="flex items-center justify-between">
                <span className="text-[#4cd7f6] font-bold">{item.report_type.toUpperCase()}</span>
                <span className="px-2 py-0.5 rounded bg-[#eab308]/20 text-[#fde047] text-[10px]">
                  {item.verification_status}
                </span>
              </div>
              <div className="text-[#dae2fc]">
                ID: {item.report_id} | Corridor: {item.corridor_id}
              </div>
              <div className="text-[#9ca3af]">
                Corroborations: {item.corroboration_count} | Reported: {item.reported_at}
                {item.distance_to_segment_m !== null ? ` | Dist: ${item.distance_to_segment_m} m` : ''}
              </div>
              {item.description && <p className="text-[#bcc9cd]">{item.description}</p>}
              <div className="flex items-center gap-2 pt-2">
                <button
                  type="button"
                  disabled={pendingReportId === item.report_id}
                  onClick={() => setConfirmTarget({ reportId: item.report_id, action: 'verify', segmentId: item.segment_id })}
                  className="px-3 py-1.5 bg-[#ef4444] hover:bg-[#dc2626] text-white font-bold rounded disabled:opacity-50"
                >
                  Verify (Promote RED)
                </button>
                <button
                  type="button"
                  disabled={pendingReportId === item.report_id}
                  onClick={() => setConfirmTarget({ reportId: item.report_id, action: 'dismiss', segmentId: item.segment_id })}
                  className="px-3 py-1.5 bg-[#374151] hover:bg-[#4b5563] text-[#dae2fc] rounded disabled:opacity-50"
                >
                  Dismiss
                </button>
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
};
