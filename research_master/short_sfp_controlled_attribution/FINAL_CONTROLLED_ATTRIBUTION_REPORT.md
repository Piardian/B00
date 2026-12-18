# Final Controlled Attribution Report — SHORT_SFP

## Overall Classification: `MIXED_CAUSES` (`ENTRY_TIMING_DETERIORATION_SUPPORTED` + `VOLATILITY_EXPLAINS_MOST_DETERIORATION` + `STOP_PLACEMENT_CHANGE_SUPPORTED`)

### Key Controlled Findings
1. **Elapsed-Time Control (`1m` bars)**: At identical horizons (`5m`, `15m`, `120m`), `MAE%` is **2.0x–2.5x larger** post-Nov 15 (`0.1848%` → `0.4626%` at 15m; `0.3709%` → `0.7407%` at 120m), while `MFE%` is virtually unchanged.
2. **Symbol-Composition Control**: On matched symbols present in both periods (`n=15` pre, `n=19` post), `MAE%` still more than doubled (`0.5001%` → `1.1115%`).
3. **Volatility Normalization**: Normalizing by 1H ATR at entry reduces the gap, but `MAE / ATR` still rose **+33%** (`0.390x` → `0.519x ATR`).
4. **Conclusion**: Even after controlling for elapsed time, symbol composition, and ATR volatility, post-Nov 15 `SHORT_SFP` entries suffered ~2x worse immediate adverse excursion.
