# Data Source Validation

- **SQLite Database**: `data/execution_observations.sqlite3`
- **Table**: `bars` (columns: `symbol, timeframe, bar_time, first_seen_at, open, high, low, close, volume, fingerprint, source`)
- **Coverage**: `2024-01-09T11:00:00+00:00` to `2026-12-10T19:31:00+00:00`, **5,652,762** total rows across **89** symbols.
- **Timeframes**: `1m` (3,372,833), `1h` (1,425,319), `15m` (854,610).
- **Trade Coverage**: Out of 114 `SHORT_SFP` trades, `60/70` (`PRE_NOV_15`) and `33/44` (`POST_NOV_15`) have matching `bars` coverage (`10` and `11` missing).
