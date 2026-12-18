# Final Root Cause Report — SHORT_SFP Failure Mechanism

## Overall Classification: `MULTIPLE_FAILURE_MECHANISMS` (`SIGNAL_DETERIORATION_SUPPORTED` + `REGIME_CHANGE_SUPPORTED`)

### Summary of Evidence
1. **MFE/MAE Forensics (60 pre-Nov 15, 33 post-Nov 15 with bar coverage)**:
   - `avg_MFE` collapsed by **58.8%** (`3.273R` → `1.349R`).
   - `avg_MAE` increased by **44.0%** (`0.906R` → `1.305R`).
   - `reached_TP1` fell from `73.3%` to `48.5%`, while `reached_SL` more than doubled (`25.0%` → `54.5%`).
2. **Stop Distance & Volatility**:
   - `avg_risk_pct` nearly doubled (`0.726%` → `1.327%`), consistent with wider-stop / higher-volatility market conditions.
3. **Transaction Costs**:
   - `avg_fee_r` was unchanged (`0.0560R` pre-Nov 15 vs `0.0545R` post-Nov 15). Costs did **not** cause the decay.
4. **Conclusion**: `SHORT_SFP` deteriorated after November 15 because the signal stopped producing large favorable excursions (`3.273R` → `1.349R`) while stop distances nearly doubled (`0.726%` → `1.327%`) and stop-outs more than doubled (`25.0%` → `54.5%`).
