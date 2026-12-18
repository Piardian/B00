# Final Validation Report — SHORT_SFP Failure Forensics

## 7 Key Answers
1. **Does MFE deterioration remain after normalizing for initial stop distance?** Only partially in mean `mfe_pct` (`1.9861%` → `1.5009%`), while median `mfe_pct` was flat (`0.7859%` → `0.7867%`). Thus, the `MFE_R` collapse (`3.273R` → `1.3492R`) was **partially a denominator effect** from `risk_pct` doubling (`0.726%` → `1.327%`).
2. **Did MAE genuinely increase in absolute/percentage terms?** **Yes, dramatically**: `mae_pct` rose from `0.3474%` (median `0.0888%`) to `1.5190%` (median `1.4377%`), with non-overlapping 95% CIs.
3. **Did TP1 reach probability genuinely decline?** **Yes**: `44/60` (`73.33%`) → `16/33` (`48.48%`).
4. **Is the stop reach increase (`25.00%` → `54.55%`) caused by market behavior, changed stop placement, or both?** **Market behavior** (adverse excursions jumped 4.4x even though stops were *wider* at `1.327%` vs `0.726%`).
5. **Are previous signal deterioration findings still supported?** `PARTIALLY_VALIDATED` (MFE_R was partly denominator-driven, but MAE_pct explosion and TP1 decline are genuine).
6. **Is regime change independently supported?** `VALIDATED` (wider stops + 4.4x adverse excursion + forward `BTC 4H ATR% >= 2.40%`).
7. **Which previous conclusion must be downgraded?** The claim that *favorable price movement* collapsed by 58.8% in absolute terms must be downgraded — median `mfe_pct` was flat (`0.786%`), whereas **adverse excursion (`mae_pct`) exploding 4.4x** is the true primary driver.
