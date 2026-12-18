# Final Causal Attribution Report — SHORT_SFP Matched Cohort

## Nihai Sınıflandırma: `MIXED_CAUSES` (Thin Common Support: `n=3` Matched Pairs)

### Yönetici Özeti & 7 Temel Sorunun Cevabı
1. **Aynı sembol, benzer ATR ve benzer stop mesafesi koşullarında SHORT_SFP'nin performansı bozulmaya devam ediyor mu?**
   - Evet, yön aynıdır (`mean_net_r`: `+0.1883R` → `-0.2237R`; `mean_mae_pct`: `0.0704%` → `0.5844%`), ancak ortak destek alanında yalnızca **3 eşleşmiş çift** (`n=3`) kaldığı için istatistiksel güç yetersizdir (`perm_p = 0.2244` MAE%, `perm_p = 1.0` Net R).
2. **Giriş kalitesini temsil eden özellikler gerçekten kötüleşmiş mi?**
   - Sabit zamanlı (`1m`) ufuklarda (`15m`: `0.1848%` → `0.4626%`) ve eşleşmiş sembollerde (`0.5001%` → `1.1115%`) erken ters hareket (`MAE%`) 2x–2.5x artmıştır.
3. **Volatilite etkisi kontrol edildiğinde MAE farkı ne kadar kalıyor?**
   - `RAW_WITH_ATR` (`31` PRE vs `33` POST) örnekleminde `1H ATR` normalizasyonu sonrası bile `MAE / ATR` **+33%** (`0.3895x` → `0.5190x`) yüksek kalmaktadır.
4. **Stop mesafesi etkisi kontrol edildiğinde performans farkı ne kadar kalıyor?**
   - Ham örneklemde `stop_pct` (`1.033%` → `1.246%`, SMD `0.295`) artmış olsa da, `stop_pct` eşleştirildiğinde (`0.778%` vs `0.857%`) bile `POST` grubu negatif (`-0.2237R`) kalmıştır.
5. **Performans kaybının en güçlü açıklaması hangisi?**
   - **Karışık nedenler (`MIXED_CAUSES`)**: Piyasa volatilitesi artışı (`atr_1h_pct`: `1.39%` → `2.25%`, SMD `0.6227`) + genişleyen stop mesafeleri + zayıflayan erken giriş zamanlaması.
6. **SHORT_SFP'nin pozitif edge'i yeniden üretilebilir mi?**
   - Mevcut kanıtlarla **hayır** (`REPEATABLE_EDGE_NOT_ESTABLISHED`).
7. **Bir sonraki mantıklı araştırma adımı nedir?**
   - Production'a dokunmadan, yalnızca `BTC 4H ATR% < 2.40%` rejiminde pasif gölge (shadow) veri toplamaya devam etmek.
