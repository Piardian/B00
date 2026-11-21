# Begonya 00 — Ay Sonu Geliştirme & İyileştirme Notları (Kasım 2026 Sonu)

Bu dosya, canlı çalışma sırasında tespit edilen ve ay sonu değerlendirmesinde birlikte ele alınacak geliştirme maddelerini içerir.

---

## 1. Canlı Giriş Sonrası Minimum Gerçek R:R (TP1 Mesafe) Filtresi
- **Kayıt Tarihi:** `2026-11-12`
- **Tetikleyen Örnek (`GALA/USD SHORT · 12.11.2026`):**
  - Sinyal seviyesi `0.001475` iken `MARKET` dolumu `0.001472` fiyattan gerçekleşti (`SL: 0.001488`, `TP1: 0.001462`).
  - Giriş hedefe doğru kayınca SL mesafesi `0.000013` yerine `0.000016`'ya çıktı, `TP1` ise sabit kaldığı için gerçek TP1 uzaklığı `1.00R` yerine **`0.625R`** seviyesine düştü.
  - Sonuçta pozisyon büyüklüğü yeni SL'ye göre kısalırken TP1 erken vurulsa bile brüt kâr `1.26 USDT`, komisyon sonrası net kâr ise yalnızca **`+1.04 USDT`** kaldı.
- **Planlanan Geliştirme (`sfp_orb_engine/binance_executor.py` → `execute_signal`):**
  1. `get_futures_market_price` / canlı `bookTicker` fiyatı alındıktan sonra, **canlı fiyattan sabit `TP1`'e ve `TP2`'ye olan gerçek R:R** yeniden hesaplanacak:
     - `actual_tp1_r = abs(tp1 - live_entry) / abs(live_entry - sl)`
     - `actual_tp2_r = abs(tp2 - live_entry) / abs(live_entry - sl)`
  2. Eğer giriş kayması yüzünden **`actual_tp1_r < 0.80`** (veya `actual_tp2_r < 1.50` / komisyon düşülmüş net R eşiğinin altında) kalıyorsa:
     - Ya emir **`PASİF LİMİT`** olarak sinyal girişinde bekletilecek (kovalamayacak),
     - Ya da işlem güvenlik amacıyla reddedilecek (`SKIP_LOW_LIVE_RR`).
  3. Eşikler ay sonu canlı istatistiklere göre (`0.75R / 0.80R / 0.85R`) backtest + canlı veriyle kalibre edilecek.
