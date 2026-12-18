# Data Attribution Audit

## 1. 55/57 Emir Eşleşme Açığı
`research_master/BINANCE_RECONCILIATION.csv` içinde `data/binance_orders.json` (57 kayıt) ile Binance `/fapi/v1/allOrders` arasında **55/57** birebir `orderId` eşleşmesi sağlanmıştır. Eşleşmeyen 2 kayıt:
- `BIN_FETUSDT_1795439005` (`FETUSDT`, `2026-11-23T13:03:25Z`, `orderId=14047095292`)
- `BIN_ICPUSDT_1795769165` (`ICPUSDT`, `2026-11-27T08:46:05Z`, `orderId=7627032387`)

Bu 2 emir, Binance `allOrders` sorgu penceresi/sembol geçmişi içinde bulunamamıştır (iptal/reddedilmiş veya borsa tarafında arşivlenmiş olabilir).

## 2. 10–14 Kasım 2026 Kazancının Atfı
- **Binance `/fapi/v1/income`**: 251 kayıt, toplam `+60.3846 USDT` realized PnL, `-8.0374 USDT` komisyon, `+0.0214 USDT` funding (net `+52.3685 USDT`).
- **B00 İç Kayıtları (`data/trade_ledger.json`)**: 10–14 Kasım 2026 arasında **33 temiz kapalı işlem** (`+13.2814R`).
- Hesap seviyesindeki USDT PnL'si ile B00 iç defterindeki `R` bazlı performans ayrı tutulmuştur; eksik `risk_pips` içeren 6 `ORPHAN_*` kayıt dışlanmıştır.
