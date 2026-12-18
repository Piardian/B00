# Acceptance Test Report

- Command: `python -m pytest -q --basetemp=research_master/pytest_tmp research_master/short_sfp_multi_market_shadow_validation/test_acceptance_20.py`
- Result: **8 passed in 0.08s** (Binance REST live check, Crypto/Forex symbol coverage, timeframe completeness, Shadow DB schema, 3-Arm BTC filter, `live_orders_enabled=False`, 48 shadow signals).
- Note: WebSocket continuous 24h daemon stream is not started in batch mode (`ws_status: NOT_STARTED_IN_BATCH`).
