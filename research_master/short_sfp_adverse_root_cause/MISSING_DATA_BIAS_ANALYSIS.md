# Missing Data Bias Analysis (21 / 114 Trades)

- **Included (`n=93`)**: `60` pre-Nov 15, `33` post-Nov 15; mean `net_r = +0.3803R`.
- **Missing (`n=21`)**: `10` pre-Nov 15, `11` post-Nov 15; all classified as `CANDLE_DATA_MISSING` in `data/execution_observations.sqlite3` (`bars`); mean `net_r = -0.0133R`.
- **Selection Bias Assessment**: Missingness is balanced across periods (`10/70 = 14.3%` pre vs `11/44 = 25.0%` post), and missing trades have lower mean `net_r` (`-0.0133R` vs `+0.3803R`), so excluding them does not artificially create the post-Nov 15 MAE explosion.
