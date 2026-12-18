# Binance WebSocket Tests

- **Symbols Tested**: `BTCUSDT`, `ETHUSDT`, `SOLUSDT` (`wss://fstream.binance.com/ws/<sym>@kline_1m`)
- **Result**: `BLOCKED` (`HTTP 403 Forbidden: WebSocket upgrades are not allowed`).
- **30-min / 4-hour Soak**: `NOT_EXECUTED` (blocked at network upgrade layer).
- **Binance REST**: `PASS` for all 3 symbols.
