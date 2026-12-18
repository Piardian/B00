# Profitable Period Forensics (10–14 Kasım 2026)

- **Örneklem**: 33 temiz kapalı işlem (`SFP_VOLUME_ANOMALY`), toplam **+13.2814R**, ortalama **+0.4025R/işlem**, medyan `0.0R`, win rate **%39.39**, profit factor **2.465**, max drawdown **2.16R**.
- **Yön Kırılımı**:
  - `SHORT` (15 işlem): **+10.2488R** (`+0.6833R/işlem`, PF `7.834`, ortalama kazanç `+1.9581R`, ortalama kayıp `-0.1666R`).
  - `LONG` (18 işlem): **+3.0326R** (`+0.1685R/işlem`, PF `1.401`).
- **Aykırı Değer Duyarlılığı**: En büyük 2 işlem (`+4.3224R` ve `+2.5867R`) toplam kârın **%52.0**'sini üretmiştir. Bu 2 işlem çıkarıldığında kalan 31 işlemin toplamı `+6.3724R` (`+0.2056R/işlem`) olmaktadır.
- **Sonuç**: Kazanç dönemi, özellikle `SHORT` yönlü `SFP_VOLUME_ANOMALY` işlemlerinde yüksek `avg_win / avg_loss` oranına (11.75x) ve düşük ortalama kayba (`-0.1666R`) dayanmaktadır.
