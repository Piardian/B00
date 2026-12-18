# OOS Failure Forensics (Son 58 İşlem)

- **Örneklem**: 58 temiz kapalı işlem (`SFP_VOLUME_ANOMALY`), toplam **-15.9331R**, ortalama **-0.2747R/işlem**, medyan `0.0R`, win rate **%27.59**, profit factor **0.431**, max drawdown **17.7202R**.
- **Yön Kırılımı**:
  - `LONG` (15 işlem): **-9.8159R** (`-0.6544R/işlem`, win rate `%13.33`, PF `0.106`).
  - `SHORT` (43 işlem): **-6.1172R** (`-0.1423R/işlem`, win rate `%32.56`, PF `0.640`).
- **Bozulma Mekanizması**:
  1. **Win rate düşüşü**: `%39.39` → `%27.59`.
  2. **Ortalama kazanç erimesi**: `+1.7189R` → `+0.7535R` (-56%).
  3. **Ortalama kayıp artışı**: `-0.4532R` → `-0.6664R` (+47%).
  4. **İleriye dönük gölge (48 aday)**: `BTC 4H ATR% >= 2.40%` (`EXTREME_VOLATILITY`) rejiminde P0 baseline `-5.878R` üretmiştir.
