# Missingness & Selection Bias Analysis

- **Included (`n=64`)**: `mean = +0.2545R`, `median = +0.4082R`, `WR = 54.69%`.
- **Missing (`n=50`)**: `mean = +0.3760R`, `median = 0.0000R`, `WR = 32.00%` (`39` PRE, `11` POST).
- **Mechanism**: Missingness is **not MCAR** — it is concentrated in `PRE_NOV_15` (`39/70 = 55.7%` missing vs `11/44 = 25.0%` post) because `1m` bars in `execution_observations.sqlite3` are sparser for earlier dates.
