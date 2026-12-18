# Hypothesis Test Results

- **Hipotez 1 (Kârlılık iki büyük işleme mi bağlı?)**: `PARTIALLY_SUPPORTED`
  - Top-2 işlem (`+6.9090R`) çıkarıldığında toplam kâr `+13.2814R` → `+6.3724R` (`+0.2056R/işlem`) seviyesine düşer; nokta tahmini pozitif kalsa da 95% CI `[-0.1512, +0.5581]` sıfırı içerir.
- **Hipotez 2 (Short SFP gerçekten avantajın kaynağı mı?)**: `PARTIALLY_SUPPORTED`
  - 193 işlemde tüm net kâr `SHORT_SFP`'den (`+35.0891R`) gelmiştir, ancak OOS'ta `SHORT_SFP` de `-6.1172R` (`-0.1423R/işlem`) kaybetmiştir.
- **Hipotez 3 (Performans neden bozuldu?)**: `PARTIALLY_SUPPORTED`
  - OOS'ta `LONG_SFP` çöküşü (`-9.8159R`), `SHORT_SFP` kazanç/kayıp oranının tersine dönmesi ve yüksek BTC volatilitesi (`BTC 4H ATR% >= 2.40%`) ile ilişkilidir.
