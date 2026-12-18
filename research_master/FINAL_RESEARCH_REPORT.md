# Begonya 00 — Final Research Report

## Executive Summary
An end-to-end, production-safe audit of **Begonya 00** (SFP + ORB engine) was completed across Binance USDⓈ-M Futures historical data, local telemetry (`data/execution_observations.sqlite3` and `telemetry/engine_telemetry.jsonl`), and the P0–P8 shadow pipeline.

**Final Classification:** `NEGATIVE_EXPECTANCY` (Baseline P0) / `INSUFFICIENT_SAMPLE` (Regime-Filtered P1–P8 in forward shadow).

## Key Findings
1. **Binance Historical Recovery & Reconciliation**:
   - Recovered **1,052** income records (`2026-07-13` to `2026-12-06`), **620** `userTrades`, and **240** `allOrders` across 44 USDT symbols.
   - **55/57** local `binance_orders.json` records matched by exact `orderId`.
   - **Nov 10–14, 2026 (+20R episode)**: Confirmed on-exchange (`+60.3846 USDT` realized PnL, `-8.0374 USDT` commission, `+0.0214 USDT` funding).
2. **Historical & Out-of-Sample Performance (193 Clean Closed Trades)**:
   - Full sample: `+21.2786R` (`+0.1103R/trade`), but heavily concentrated in Fold 1 (`+18.58R`) and Fold 3 (`+13.42R`).
   - **Independent OOS (last 58 trades)**: `-15.9331R` (`-0.2747R/trade`, 95% CI `[-0.4824, -0.0616]`, win rate `27.59%`, PF `0.431`).
3. **Forward Shadow Evaluation (48 Candidates, Dec 6–10, 2026)**:
   - **P0 Baseline**: 11 closed trades = `-5.878R` (`-0.534R/trade`).
   - **P1/P5/P6/P7/P8 (BTC Regime Filter)**: Vetoed 48/48 candidates (`BTC 4H ATR% >= 2.40%`), avoiding `-5.878R` of losses, but leaving 0 executed trades in the forward window.

## Conclusion
Begonya 00's baseline SFP + ORB engine does **not** demonstrate a repeatable, positive-expectancy edge out-of-sample or in forward shadow trading. The BTC volatility regime filter (P1) successfully prevented `-5.878R` of forward losses, but requires a longer forward sample across non-extreme-volatility regimes before any promotion.
