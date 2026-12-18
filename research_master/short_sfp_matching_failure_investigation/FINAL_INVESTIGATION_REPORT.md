# Final Investigation Report — Matching Failure & Missing Data

## Nihai Sınıflandırma: `COMBINED_DATA_AND_MATCHING_LIMITATION`

1. **Neden yalnızca 3 eşleşmiş çift çıktı?** Hem 50/114 işlemin `1m`/`1h` bar verisi eksik olduğu için havuz `31 PRE + 33 POST`'a daralmıştır, hem de kalanlarda `ATR` (`SMD = 0.6227`) ve `Stop%` (`SMD = 0.2950`) dağılımları arasında gerçek bir ortak destek darlığı vardır (`0.25%`→2, `0.50%`→3, `1.00%`→7, `2.00%`→11 çift).
2. **Eksik 50 işlem sonuçları çarpıtıyor mu?** Eksik 50 işlemin `39`'u `PRE_NOV_15` dönemindedir ve ortalama `+0.3760R` (`WR %32.00`) üretmiştir; bu durum `PRE` dönemindeki erken bar kapsamının daha düşük olduğunu göstermektedir.
3. **Sonuç**: Önceki `n=3` eşleştirmesi hem veri kapsamı eksikliğinden hem de gerçek rejim kaymasından kaynaklanan ortak destek darlığından dolayı kesin nedensel ayrım için yetersizdir.
