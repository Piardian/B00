# Forex Provider Tests

- **TwelveData**: `NOT_EXECUTED` (`TWELVEDATA_API_KEY` is `UNSET` in `.env`).
- **yfinance (`EURUSD=X`, `GBPUSD=X`, `JPY=X`, `GC=F`)**: `FAIL` (`ZoneInfoNotFoundError: Europe/London` / `America/New_York`, `rows=0`).
- **SQLite Cache (`data/execution_observations.sqlite3`)**: `DATA_OK` (ayrı tutulmuştur, canlı veri olarak raporlanmamıştır).
