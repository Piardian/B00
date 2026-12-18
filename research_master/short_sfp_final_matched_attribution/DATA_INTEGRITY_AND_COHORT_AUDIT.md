# Data Integrity & Cohort Audit

- **Stop Table (`ACTUAL_STOP_RECONSTRUCTION.csv`)**: `70` PRE, `44` POST (`114` total `SHORT_SFP` trades).
- **ATR Table (`ATR_NORMALIZED_EXCURSIONS.csv`)**: `31` PRE, `33` POST (`64` total trades with `1m` + `1h` bar coverage at entry).
- **Sample Difference**: `50` trades (`39` PRE, `11` POST) lacked `1m` or `1h` `bars` in `data/execution_observations.sqlite3` and were not silently imputed.
- **Common Support**: Exact symbol + `ATR <= 0.5%` + `Stop <= 0.5%` caliper matching yielded only **3 matched pairs** (`n=3`), demonstrating thin common support between PRE and POST regimes (`raw ATR SMD = 0.6227`).
