import React from 'react';
import { WeatherFreshnessStatus } from '../types/telemetry';

interface WeatherFreshnessBannerProps {
  status: WeatherFreshnessStatus;
  source?: string | null;
  ageMinutes?: number | null;
  lastValidTimestamp?: string | null;
  missingDetails?: string | null;
}

export const WeatherFreshnessBanner: React.FC<WeatherFreshnessBannerProps> = ({
  status,
  source,
  ageMinutes,
  lastValidTimestamp,
  missingDetails,
}) => {
  const isFresh = status === 'FRESH';
  const isStale = status === 'DATA_STALE';

  const containerCls = isFresh
    ? 'bg-[#14b8a6]/10 border-[#14b8a6]/40 text-[#99f6e4]'
    : isStale
    ? 'bg-[#eab308]/15 border-[#eab308]/50 text-[#fde047]'
    : 'bg-[#ef4444]/15 border-[#ef4444]/50 text-[#fca5a5]';

  return (
    <div className={`p-3 rounded-lg border font-mono text-xs flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2 ${containerCls}`}>
      <div className="flex flex-col gap-0.5">
        <div className="flex items-center gap-2 font-bold">
          <span>WEATHER STATUS: {status}</span>
          {source && <span className="text-[11px] opacity-80">[{source}]</span>}
        </div>
        <div className="text-[11px] opacity-90">
          {ageMinutes !== null && ageMinutes !== undefined
            ? `Data age: ${Math.round(ageMinutes)} min`
            : 'Data age: Unavailable'}
          {lastValidTimestamp ? ` | Last valid obs: ${lastValidTimestamp}` : ''}
        </div>
      </div>
      {missingDetails && (
        <div className="text-[11px] opacity-90 max-w-md">
          {missingDetails}
        </div>
      )}
    </div>
  );
};
