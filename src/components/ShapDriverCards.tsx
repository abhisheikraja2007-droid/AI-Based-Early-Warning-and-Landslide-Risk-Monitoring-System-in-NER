import React from 'react';
import { ShapDriver } from '../types/telemetry';

interface ShapDriverCardsProps {
  drivers: ShapDriver[];
  title?: string;
}

export const ShapDriverCards: React.FC<ShapDriverCardsProps> = ({
  drivers,
  title = 'Top-3 SHAP Risk Drivers (Log-Odds Baseline Attribution)',
}) => {
  if (!drivers || drivers.length === 0) {
    return (
      <div className="p-3 bg-[#131b2e] border border-[#222a3d] rounded-lg text-xs font-mono text-[#869397]">
        SHAP explanation unavailable for this segment/frame.
      </div>
    );
  }

  const maxAbs = Math.max(
    0.1,
    ...drivers.map((d) => Math.abs(d.shap_contribution))
  );

  return (
    <div className="p-3 bg-[#131b2e] border border-[#222a3d] rounded-lg flex flex-col gap-2.5">
      <div className="flex items-center justify-between">
        <span className="font-mono text-[11px] uppercase tracking-wider text-[#4cd7f6] font-bold">
          {title}
        </span>
        <span className="text-[10px] font-mono text-[#869397]">Zero Baseline</span>
      </div>

      <div className="flex flex-col gap-2">
        {drivers.slice(0, 3).map((d) => {
          const isPositive = d.shap_contribution >= 0;
          const pctWidth = Math.min(100, (Math.abs(d.shap_contribution) / maxAbs) * 100);
          return (
            <div key={d.feature} className="flex flex-col gap-1 text-xs font-mono">
              <div className="flex items-center justify-between">
                <span className="text-[#dae2fc] font-semibold">{d.feature}</span>
                <div className="flex items-center gap-2">
                  <span className="text-[#869397]">
                    {d.value !== null && Number.isFinite(d.value) ? d.value.toFixed(2) : 'Unavailable'}
                  </span>
                  <span
                    className={`font-bold ${
                      isPositive ? 'text-[#ffb3ad]' : 'text-[#14b8a6]'
                    }`}
                  >
                    {isPositive ? '+' : ''}
                    {d.shap_contribution.toFixed(4)}
                  </span>
                </div>
              </div>
              <div className="relative h-2 bg-[#0b1326] rounded overflow-hidden border border-[#222a3d]">
                <div
                  className={`h-full ${isPositive ? 'bg-[#ef4444]' : 'bg-[#14b8a6]'}`}
                  style={{ width: `${pctWidth}%` }}
                />
              </div>
              <span className="text-[10px] text-[#869397]">
                {d.direction === 'INCREASES_RISK' ? 'Increases risk vs baseline' : 'Decreases risk vs baseline'}
              </span>
            </div>
          );
        })}
      </div>

      <p className="text-[10px] text-[#869397] leading-snug border-t border-[#222a3d] pt-1.5">
        SHAP values measure signed log-odds contribution relative to the model&apos;s baseline expectation, not probability percentages or causal proof.
      </p>
    </div>
  );
};
