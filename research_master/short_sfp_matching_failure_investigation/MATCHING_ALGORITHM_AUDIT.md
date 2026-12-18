# Matching Algorithm Audit

- **Caliper**: `0.5%` is an absolute percentage-point tolerance (`abs(pre_atr_pct - post_atr_pct) <= 0.5` and `abs(pre_stop_pct - post_stop_pct) <= 0.5`).
- **Symbol Matching**: Exact symbol equality (`pr['symbol'] == po['symbol']`).
- **Algorithm**: Greedy 1-to-1 nearest-neighbor matching **without replacement** (`used_pre` set), iterating `POST_NOV_15` trades chronologically.
- **Why only 3 pairs?**: Out of 114 trades, 50 lack `1m` or `1h` bars (`31` PRE, `33` POST remain), and within exact-symbol pairs, `ATR` (`SMD = 0.6227`) and `Stop%` (`SMD = 0.2950`) have very thin overlap (`2` pairs at `0.25%`, `3` at `0.50%`, `7` at `1.00%`, `11` at `2.00%`).
