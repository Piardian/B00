# Final Adverse Excursion Root Cause Report

## Primary Mechanisms
- `ADVERSE_MARKET_MOVEMENT_SUPPORTED`
- `STOP_PLACEMENT_CHANGE_SUPPORTED`
- `VOLATILITY_EFFECT_SUPPORTED`
- `ENTRY_TIMING_FAILURE_SUPPORTED` (early 1–5 bar MAE doubled: `0.0714%` → `0.1301%` at bar 1, `0.1110%` → `0.2478%` at bar 5)

## 6 Key Answers
1. **Why did MAE increase?** Post-Nov 15 `SHORT_SFP` trades experienced both ~2x larger immediate adverse movement (bars 1–5) and a 4.4x larger full-trade `mae_pct` (`0.3474%` → `1.5190%`).
2. **Did the increase remain after volatility/stop normalization?** Yes: `mae_r` rose from `0.9061R` to `1.3049R` even though `risk_pct` nearly doubled (`0.726%` → `1.327%`).
3. **Did stop placement change?** Yes: `avg_risk_pct` nearly doubled (`0.726%` → `1.327%`), reflecting wider stops in higher-volatility conditions.
4. **Did adverse movement happen immediately after entry?** Partly: bar-1 MAE% nearly doubled (`0.0714%` → `0.1301%`), and then expanded further to `1.5190%`.
5. **Are the 21 missing trades biasing the results?** No: missingness is `14.3%` pre vs `25.0%` post (`CANDLE_DATA_MISSING`), and missing trades averaged `-0.0133R`.
6. **Is the deterioration primarily signal-related, market-related, or execution-related?** Primarily **market/volatility-related** combined with **weaker immediate entry timing**.
