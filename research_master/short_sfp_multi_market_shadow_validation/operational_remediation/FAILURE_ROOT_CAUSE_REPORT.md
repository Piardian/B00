# Failure Root Cause Report

1. **Binance Futures WebSocket (`BTCUSDT`, `ETHUSDT`, `SOLUSDT`)**: `InvalidStatus(HTTP 403 Forbidden: b'WebSocket upgrades are not allowed\n')`. Ağ/proxy katmanında WebSocket upgrade engellenmiştir (`BLOCKED`).
2. **Forex `yfinance` (`EURUSD=X`, `GBPUSD=X`, `JPY=X`, `GC=F`)**: `ZoneInfoNotFoundError('No time zone found with key Europe/London' / 'America/New_York')` nedeniyle `rows=0` (`tzdata` eksikliği).
3. **TwelveData**: `.env` dosyasında `TWELVEDATA_API_KEY` tanımlı değildir (`UNSET`).
4. **Gemini HTTP 503**: Önceki oturumlardaki geçici LLM sağlayıcı kapasite hatasıdır; piyasa veri kaynağı hatası değildir.
