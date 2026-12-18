# Final Edge Survival Report — Begonya 00

## Genel Sınıflandırma: `REPEATABLE_EDGE_NOT_ESTABLISHED`

### 7 Temel Sorunun Cevabı
1. **En büyük iki işlem çıkarıldığında tarihsel kârlılık devam ediyor mu?** Nokta tahmini olarak evet (`+6.3724R`, `+0.2056R/işlem`), ancak kârın `%52.02`'si bu 2 işlemden gelmektedir ve 95% CI `[-0.1512, +0.5581]` istatistiksel anlamlılık göstermemektedir.
2. **Short SFP'nin pozitif performansına dair yeterli kanıt var mı?** Tarihsel tam örneklemde (`114` işlem, `+35.0891R`, CI `[+0.1008, +0.5181]`) güçlü görünse de, bağımsız OOS'ta başarısız olduğu için tekrarlanabilir edge kanıtı yetersizdir.
3. **OOS döneminde Short SFP de başarısız mı?** Evet (`43` işlem, `-6.1172R`, `-0.1423R/işlem`, WR `%32.56`, PF `0.640`).
4. **Performans bozulmasının en güçlü veri destekli açıklaması nedir?** `LONG_SFP` çöküşü (`-9.8159R`, `%13.33` WR) ile birlikte `SHORT_SFP`'de ortalama kazancın düşmesi (`+1.9581R` → `+0.7777R`) ve ortalama kaybın büyümesidir (`-0.1666R` → `-0.5864R`).
5. **Piyasa rejimi mi, setup performansı mı, execution mı daha belirleyici görünüyor?** Setup yönü (`LONG_SFP` vs `SHORT_SFP`) ve piyasa volatilite rejimi (`BTC 4H ATR% >= 2.40%`) en belirleyici faktörlerdir.
6. **Bugün B00 için doğrulanmış pozitif expectancy var mı?** Hayır.
7. **İleri araştırmaya değer, veriye dayalı hangi hipotez kaldı?** `BTC 4H ATR% < 2.40%` rejiminde `SHORT_SFP` işlemlerinin ileriye dönük pasif gölge takibi.
