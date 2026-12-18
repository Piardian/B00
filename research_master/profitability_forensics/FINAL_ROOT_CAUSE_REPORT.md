# Final Root Cause Report — Begonya 00

## Nihai Karar: `HISTORICAL_EDGE_CONFIRMED_OOS_FAILED` (ve `NO_REPRODUCIBLE_EDGE`)

### 7 Temel Sorunun Cevabı
1. **B00 gerçekten geçmişte pozitif performans üretti mi?** Evet: 193 temiz kapalı işlemde `+21.2786R` (`+0.1103R/işlem`), 10–14 Kasım 2026'da ise 33 işlemde `+13.2814R` (`+0.4025R/işlem`) üretmiştir.
2. **Bu performansın ne kadarı Binance kayıtlarıyla B00'a atfedilebiliyor?** `binance_orders.json` içindeki emirlerin `55/57`'si birebir `orderId` ile doğrulanmıştır; 10–14 Kasım dönemindeki `+60.3846 USDT` realized PnL (`+52.3685 USDT` net) Binance `/fapi/v1/income` kayıtlarında mevcuttur.
3. **Pozitif performansı üreten somut ortak özellikler var mı?** 10–14 Kasım kârı ağırlıklı olarak `SHORT` yönlü `SFP_VOLUME_ANOMALY` işlemlerinden (`+10.2488R`, PF `7.834`, çok düşük ortalama kayıp `-0.1666R`) ve en büyük 2 işlemden (`%52.0` pay) gelmiştir.
4. **OOS kaybını açıklayan somut özellikler var mı?** Son 58 OOS işleminde (`-15.9331R`, `-0.2747R/işlem`) win rate `%39.39`'dan `%27.59`'a düşmüş, ortalama kazanç `+1.7189R`'dan `+0.7535R`'a erimiş, ortalama kayıp `-0.4532R`'dan `-0.6664R`'a büyümüş ve `LONG` işlemler `-9.8159R` (`%13.33` WR) kaybetmiştir.
5. **Performans belirli bir piyasa rejimine bağımlı mı?** İleriye dönük gölge testte (48 aday) `BTC 4H ATR% >= 2.40%` (`EXTREME_VOLATILITY`) rejiminde baseline `-5.878R` kaybetmiştir; bu da yüksek volatilite rejiminde sistemin başarısız olduğunu göstermektedir.
6. **Şu an doğrulanmış bir pozitif expectancy var mı?** Hayır. Tam örneklem CI `[-0.0462, +0.2737]`, OOS CI `[-0.4824, -0.0616]`'dır.
7. **Daha ileri araştırmaya değer, veriye dayalı bir hipotez kaldı mı?** Evet: `BTC 4H ATR% < 2.40%` (normal volatilite) rejiminde `SHORT` yönlü `SFP_VOLUME_ANOMALY` işlemlerinin ileriye dönük gölge toplanması, ancak şu an için doğrulanmış bir edge değildir.
