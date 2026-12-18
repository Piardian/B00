# MFE / MAE Comparison (PRE_NOV_15 vs POST_NOV_15)

| Metric | PRE_NOV_15 (`n=70`, `with_bars=60`) | POST_NOV_15 (`n=44`, `with_bars=33`) | Change |
|---|---:|---:|---:|
| `avg_net_r` | `+0.6056R` | `-0.1660R` | `-0.7716R` |
| `avg_MFE` | `3.273R` | `1.349R` | `-58.8%` |
| `avg_MAE` | `0.906R` | `1.305R` | `+44.0%` |
| `reached_TP1` | `73.3%` | `48.5%` | `-24.8 pp` |
| `reached_SL` | `25.0%` | `54.5%` | `+29.5 pp` |
| `avg_risk_pct` | `0.726%` | `1.327%` | `+82.8%` |
| `avg_fee_r` | `0.0560R` | `0.0545R` | `-2.7%` |

## Key Answers
- **Did trades stop producing favorable excursions?** Yes: `avg_MFE` collapsed from `3.273R` to `1.349R` (`-58.8%`).
- **Did adverse excursions increase?** Yes: `avg_MAE` rose from `0.906R` to `1.305R` (`+44.0%`).
- **Did trades reach SL more often?** Yes: `reached_SL` more than doubled from `25.0%` to `54.5%`.
- **Conclusion**: The primary failure is **signal/excursion deterioration under wider-stop/higher-volatility conditions**, not exit management or fee inflation.
