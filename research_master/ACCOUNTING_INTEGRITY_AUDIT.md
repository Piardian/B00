# Accounting Integrity Audit

1. **Corrupted `ORPHAN_*` R-values**: 6 `ORPHAN_*` records in `data/trade_ledger.json` had `risk_pips=None`, producing extreme `net_r` values (up to `-6.37e13 R`). These were isolated and excluded from clean statistical evaluation, leaving **193 clean closed trades**.
2. **Binance USDⓈ-M Reconciliation**: 55/57 records in `data/binance_orders.json` matched exact exchange `orderId`s in `/fapi/v1/allOrders`.
3. **Nov 10–14, 2026 (+20R Episode)**: Confirmed on Binance USDⓈ-M Futures via `/fapi/v1/income` (251 records: `+60.3846 USDT` realized PnL, `-8.0374 USDT` commission, `+0.0214 USDT` funding, net `+52.3685 USDT`).
4. **Nov 23, 2026 Discrepancy**: `binance_orders.json` has 7 local records; exact `orderId` matching reconciles them against 35 exchange orders and 93 fills on that date.
