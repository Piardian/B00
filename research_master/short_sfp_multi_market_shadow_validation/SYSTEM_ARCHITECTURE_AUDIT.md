# System Architecture Audit

- **Crypto**: `sfp_orb_engine/data_provider.py` + Binance Futures REST (`https://fapi.binance.com/fapi/v1/klines`).
- **Forex & Commodities**: Shared SQLite cache (`data/execution_observations.sqlite3`) backed by TwelveData / yfinance fallback.
- **Shadow Isolation**: `research_master/short_sfp_multi_market_shadow_validation/shadow_engine.py` operates completely isolated from production (`live_orders_enabled: false`).
