# Phase 6 — Model Requalification & Promotion Policy

## 1. Eligibility Gate
Challenger training in `ml/phase6_requalification.py` is gated by:
- Minimum verified, rainfall-aligned landslide events (`>= 20`)
- Multi-year temporal diversity (`>= 2` aligned years)
- Availability of spatial (DEM/SAR) and sub-daily weather modalities

When these thresholds are not met, the Phase 3 champion (`checkpoints/landslide_temporal_xgb.json`) is retained without blind retraining.

## 2. Safety & Promotion Rules
1. Evaluate champion vs. challenger on identical `2,000 m`-buffered spatial CV and temporal holdout splits.
2. Fit Platt calibration strictly on OOF raw margins.
3. Verify selective `+1` monotonicity on `rain_1h`, `rain_3h`, `rain_24h`, `api_7d`, `api_30d`.
4. Verify TreeSHAP additivity in raw margin space.
5. Never auto-promote a challenger without explicit operator approval.
