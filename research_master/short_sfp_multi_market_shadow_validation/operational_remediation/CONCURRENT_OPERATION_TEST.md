# Concurrent Operation Test

- Crypto REST (`BTCUSDT`, `ETHUSDT`, `SOLUSDT`) succeeded (`3/3`) while Forex `yfinance` failed (`0/4`) due to `ZoneInfoNotFoundError` — fault isolation confirmed.
- 30-minute continuous concurrent soak was `NOT_EXECUTED` because WebSocket upgrades are `BLOCKED` (`HTTP 403`).
