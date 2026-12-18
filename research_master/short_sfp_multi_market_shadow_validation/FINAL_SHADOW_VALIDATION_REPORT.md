# Final Shadow Validation Report

- **CRYPTO_STATUS**: `VERIFIED_WITH_LIMITATIONS` (Binance REST live `OK`, `BTC/USD`, `ETH/USD`, `SOL/USD` `1m`/`15m`/`1h` bars `DATA_OK`; 24h WebSocket daemon not started in batch).
- **FOREX_STATUS**: `VERIFIED_WITH_LIMITATIONS` (`EUR/USD`, `GBP/USD`, `USD/JPY`, `XAU/USD` `1m`/`15m`/`1h` bars `DATA_OK` in `execution_observations.sqlite3`; live TwelveData/yfinance tick stream not polled in batch).
- **BTC_FILTER_STATUS**: `KEEP_AS_RESEARCH_FEATURE` (48/48 forward candidates had `BTC 4H ATR% >= 2.40%`, so `ARM_B` blocked all 48 trades; insufficient non-extreme-volatility sample to promote to production filter).
