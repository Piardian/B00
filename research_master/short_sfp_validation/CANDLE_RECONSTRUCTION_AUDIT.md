# Candle Reconstruction Audit

- **Timezone**: UTC (`+00:00`) across both `trade_ledger.json` and `bars`.
- **Short Direction**: Favorable excursion = `entry - min(low)`; adverse excursion = `max(high) - entry`.
- **Ambiguity**: `3/60` (`PRE_NOV_15`) and `1/33` (`POST_NOV_15`) trades had at least one candle touching both `SL` and `TP1`; these are explicitly flagged in `TRADE_COVERAGE_AUDIT.csv` and `TP_SL_DENOMINATOR_AUDIT.csv`.
- **Consistency**: Identical SQLite query and excursion logic applied to both periods.
