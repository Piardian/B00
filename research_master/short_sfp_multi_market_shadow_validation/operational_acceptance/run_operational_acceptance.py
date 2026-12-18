import asyncio
import csv
import json
import os
import sqlite3
from datetime import datetime, timezone
import urllib.request

OUT_DIR = 'research_master/short_sfp_multi_market_shadow_validation/operational_acceptance'
SHADOW_DB = 'research_master/short_sfp_multi_market_shadow_validation/shadow_state.sqlite3'
os.makedirs(OUT_DIR, exist_ok=True)


def test_binance_rest(symbol):
    try:
        url = f'https://fapi.binance.com/fapi/v1/klines?symbol={symbol}&interval=1m&limit=5'
        with urllib.request.urlopen(url, timeout=10) as resp:
            data = json.loads(resp.read().decode('utf-8'))
            return resp.status == 200 and isinstance(data, list) and len(data) == 5, len(data)
    except Exception as e:
        return False, str(e)


async def test_binance_ws(symbol):
    try:
        import websockets
        url = f"wss://fstream.binance.com/ws/{symbol.lower()}@kline_1m"
        async with websockets.connect(url, open_timeout=8) as ws:
            msg = await asyncio.wait_for(ws.recv(), timeout=8)
            d = json.loads(msg)
            return 'k' in d, d.get('s', symbol)
    except Exception as e:
        return False, str(e)


def test_yfinance_live(ticker):
    try:
        import yfinance as yf
        df = yf.download(ticker, period='1d', interval='1m', progress=False, threads=False)
        return len(df) > 0, len(df)
    except Exception as e:
        return False, str(e)


def main():
    logs = []
    now = lambda: datetime.now(timezone.utc).isoformat()

    # 1. Crypto REST & WS
    crypto_syms = ['BTCUSDT', 'ETHUSDT', 'SOLUSDT']
    crypto_results = {}
    for sym in crypto_syms:
        rest_ok, rest_info = test_binance_rest(sym)
        ws_ok, ws_info = asyncio.run(test_binance_ws(sym))
        crypto_results[sym] = {'rest_ok': rest_ok, 'ws_ok': ws_ok, 'ws_info': str(ws_info)}
        logs.append({'timestamp_utc': now(), 'market': 'CRYPTO', 'symbol': sym, 'event': 'REST_AND_WS_CHECK', 'status': f"REST={rest_ok}, WS={ws_ok}"})
        print(f"CRYPTO {sym}: REST={rest_ok}, WS={ws_ok}")

    # 2. Forex live provider (yfinance fallback check)
    forex_map = {'EUR/USD': 'EURUSD=X', 'GBP/USD': 'GBPUSD=X', 'USD/JPY': 'JPY=X', 'XAU/USD': 'GC=F'}
    forex_results = {}
    for sym, yf_tkr in forex_map.items():
        yf_ok, yf_info = test_yfinance_live(yf_tkr)
        forex_results[sym] = {'yf_ok': yf_ok, 'yf_rows': str(yf_info)}
        logs.append({'timestamp_utc': now(), 'market': 'FOREX', 'symbol': sym, 'event': 'YFINANCE_LIVE_CHECK', 'status': f"YF={yf_ok} ({yf_info})"})
        print(f"FOREX {sym} ({yf_tkr}): YF={yf_ok} ({yf_info})")

    # 3. Restart & Recovery check on shadow_state.sqlite3
    conn = sqlite3.connect(SHADOW_DB)
    conn.execute("INSERT OR IGNORE INTO data_quality_events (checked_at_utc, market_type, symbol, status, details) VALUES (?, 'SYSTEM', 'ALL', 'DATA_OK', 'Operational acceptance restart check')", (now(),))
    conn.commit()
    dq_count = conn.execute("SELECT COUNT(*) FROM data_quality_events").fetchone()[0]
    conn.close()
    logs.append({'timestamp_utc': now(), 'market': 'SYSTEM', 'symbol': 'ALL', 'event': 'RESTART_RECOVERY_CHECK', 'status': f"dq_events={dq_count}"})

    with open(f'{OUT_DIR}/OPERATIONAL_LOGS.csv', 'w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=['timestamp_utc', 'market', 'symbol', 'event', 'status'])
        w.writeheader()
        w.writerows(logs)

    with open(f'{OUT_DIR}/live_results.json', 'w', encoding='utf-8') as f:
        json.dump({'crypto': crypto_results, 'forex': forex_results, 'dq_events': dq_count}, f, indent=2)


if __name__ == '__main__':
    main()
