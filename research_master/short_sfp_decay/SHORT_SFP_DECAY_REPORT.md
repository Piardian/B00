# Short SFP Edge Decay & Regime Attribution Report

## Karar Sınıflandırması: `TEMPORAL_DECAY` + `REGIME_DEPENDENT` (`NO_REPRODUCIBLE_EDGE`)

### 7 Temel Sorunun Cevabı
1. **Short SFP avantajı hangi tarihlerde güçlüydü?** `2026-10-12..2026-10-18` (`+22.06R`, WR `%70`) ve `2026-11-08..2026-11-14` (`+16.62R` ve `+14.14R` pencereleri). OOS öncesi 71 işlem toplam **+41.2062R** üretmiştir.
2. **Performans hangi dönemde bozulmaya başladı?** `2026-11-15` tarihinden itibaren. `71-90` (`-4.1851R`), `81-100` (`-7.2027R`) ve `91-110` (`-2.8773R`) pencerelerinde kalıcı negatif expectancy gözlenmiştir (OOS 43 işlem: **-6.1172R**).
3. **Bozulma piyasa rejimiyle açıklanabiliyor mu?** Kısmen: İleriye dönük 48 adayda `BTC 4H ATR% >= 2.40%` (`EXTREME_VOLATILITY`) rejiminde baseline `-5.878R` kaybetmiştir.
4. **Belirli sembol veya saatlerde avantaj devam ediyor mu?** OOS döneminde sembol ve saat bazlı alt gruplarda örneklem sayıları küçüktür ve tekrarlanabilir pozitif edge doğrulanamamıştır.
5. **Execution maliyetleri bozulmanın önemli bir kısmını açıklıyor mu?** Hayır; maliyetler (`fee_r`) sabit/düşük bir sürtünmedir, asıl bozulma win rate'in (`%55-80` → `%25-32.5`) ve ortalama kazancın düşmesinden kaynaklanmaktadır.
6. **Short SFP için bugün doğrulanabilir pozitif expectancy var mı?** Hayır.
7. **İleri araştırmaya değer bir hipotez kaldı mı?** `BTC 4H ATR% < 2.40%` (normal volatilite) rejiminde `SHORT_SFP` işlemlerinin pasif gölge takibi.
