# Begonya 00 Telemetry Schema

## Primary Tables (`data/execution_observations.sqlite3`)
1. `regime_shadow_candidates` (48 rows, 9 columns): Captures candidate signals with timestamps, symbol, direction, entry, stop_loss, tp1, tp2, and payload metadata.
2. `bars` (5,647,577 rows): Historical OHLCV bars used for causal feature computation and execution simulation.
3. `macro_snapshots` (516 rows): Macro bias gate snapshots.
4. `trade_snapshots` (37,206 rows): Intraday trade state snapshots.

## JSONL Stream (`telemetry/engine_telemetry.jsonl`)
- Append-only JSONL stream of engine lifecycle events, candidate evaluations, and execution states.
- Extracted research snapshot: `research_master/TELEMETRY_EVENTS.jsonl`.
