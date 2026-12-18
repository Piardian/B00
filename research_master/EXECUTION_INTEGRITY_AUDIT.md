# Execution Integrity Audit

- **Live Account**: Binance USDⓈ-M Futures (`dualSidePosition: False`, One-Way Mode), active wallet balance `74.40 USDT`.
- **Forward Shadow Simulation**:
  - Uses 1-minute OHLC bars from `data/execution_observations.sqlite3` (`bars`: 5,647,577 rows).
  - Conservative stop-first handling on ambiguous intrabar candles.
  - Explicit `0.08R` per completed trade cost assumption (not claimed as broker-confirmed PnL).
  - Cost stress tested across `0.04R`, `0.08R`, `0.12R`, and `0.16R`.
