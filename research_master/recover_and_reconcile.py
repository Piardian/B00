import os
import time
import hmac
import hashlib
import json
import csv
from urllib.parse import urlencode
from datetime import datetime, timezone, timedelta
import requests
from dotenv import load_dotenv

load_dotenv('.env')

API_KEY = os.getenv('BINANCE_API_KEY', '').strip()
API_SECRET = os.getenv('BINANCE_API_SECRET', '').strip()
TESTNET = os.getenv('BINANCE_TESTNET', 'false').strip().lower() == 'true'
BASE_FAPI = 'https://testnet.binancefuture.com' if TESTNET else 'https://fapi.binance.com'

OUT_DIR = 'research_master'
os.makedirs(OUT_DIR, exist_ok=True)


def signed_get(path: str, params: dict | None = None):
    params = dict(params or {})
    params['timestamp'] = int(time.time() * 1000)
    params.setdefault('recvWindow', 10000)
    qs = urlencode(params)
    sig = hmac.new(API_SECRET.encode('utf-8'), qs.encode('utf-8'), hashlib.sha256).hexdigest()
    url = f"{BASE_FAPI}{path}?{qs}&signature={sig}"
    headers = {'X-MBX-APIKEY': API_KEY}
    r = requests.get(url, headers=headers, timeout=20)
    if r.status_code != 200:
        return r.status_code, r.text
    return r.status_code, r.json()


def ts_iso(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat()


def fetch_all_income(days_back: int = 180):
    """Paginate /fapi/v1/income in 7-day chunks backwards."""
    end_ms = int(time.time() * 1000)
    start_limit_ms = end_ms - days_back * 86400 * 1000
    chunk_ms = 7 * 86400 * 1000
    all_rows = []
    seen = set()

    cur_end = end_ms
    while cur_end > start_limit_ms:
        cur_start = max(start_limit_ms, cur_end - chunk_ms)
        page_start = cur_start
        while True:
            code, data = signed_get('/fapi/v1/income', {
                'startTime': page_start,
                'endTime': cur_end,
                'limit': 1000
            })
            if code != 200 or not isinstance(data, list) or not data:
                break
            for row in data:
                key = (row.get('tranId'), row.get('time'), row.get('incomeType'), row.get('symbol'), row.get('income'))
                if key not in seen:
                    seen.add(key)
                    all_rows.append(row)
            if len(data) < 1000:
                break
            last_t = data[-1]['time']
            if last_t <= page_start:
                break
            page_start = last_t + 1
            time.sleep(0.1)
        cur_end = cur_start - 1
        time.sleep(0.05)

    all_rows.sort(key=lambda x: x['time'])
    return all_rows


def fetch_symbol_trades_and_orders(symbols: list[str], days_back: int = 180):
    end_ms = int(time.time() * 1000)
    start_limit_ms = end_ms - days_back * 86400 * 1000
    chunk_ms = 7 * 86400 * 1000

    all_trades = []
    all_orders = []
    seen_t = set()
    seen_o = set()

    for sym in symbols:
        cur_end = end_ms
        while cur_end > start_limit_ms:
            cur_start = max(start_limit_ms, cur_end - chunk_ms)
            # userTrades
            code, trades = signed_get('/fapi/v1/userTrades', {
                'symbol': sym,
                'startTime': cur_start,
                'endTime': cur_end,
                'limit': 1000
            })
            if code == 200 and isinstance(trades, list):
                for t in trades:
                    k = (sym, t.get('id'))
                    if k not in seen_t:
                        seen_t.add(k)
                        all_trades.append(t)
            # allOrders
            code_o, orders = signed_get('/fapi/v1/allOrders', {
                'symbol': sym,
                'startTime': cur_start,
                'endTime': cur_end,
                'limit': 1000
            })
            if code_o == 200 and isinstance(orders, list):
                for o in orders:
                    k = (sym, o.get('orderId'))
                    if k not in seen_o:
                        seen_o.add(k)
                        all_orders.append(o)
            cur_end = cur_start - 1
            time.sleep(0.05)

    all_trades.sort(key=lambda x: x['time'])
    all_orders.sort(key=lambda x: x['time'])
    return all_trades, all_orders


def main():
    print("1. Fetching all Binance FAPI income records (180 days)...")
    income = fetch_all_income(days_back=180)
    print(f"   Recovered {len(income)} income records.")
    if income:
        print(f"   Range: {ts_iso(income[0]['time'])} -> {ts_iso(income[-1]['time'])}")

    # Collect symbols from income + local files
    symbols = set()
    for r in income:
        if r.get('symbol'):
            symbols.add(r['symbol'])

    with open('data/binance_orders.json', 'r', encoding='utf-8') as f:
        binance_orders_local = json.load(f)
    for o in binance_orders_local:
        if o.get('binance_symbol'):
            symbols.add(o['binance_symbol'])

    with open('data/trade_ledger.json', 'r', encoding='utf-8') as f:
        trade_ledger = json.load(f)
    with open('data/hybrid_ledger.json', 'r', encoding='utf-8') as f:
        hybrid_ledger = json.load(f)

    # Normalize symbols like BTC/USDT -> BTCUSDT if needed
    for t in trade_ledger + hybrid_ledger:
        s = t.get('symbol', '')
        if '/' in s:
            base, quote = s.split('/', 1)
            if quote in ('USD', 'USDT'):
                symbols.add(f"{base}USDT")

    sym_list = sorted(s for s in symbols if s.endswith('USDT'))
    print(f"2. Fetching userTrades & allOrders for {len(sym_list)} USDT symbols: {sym_list}")
    trades, orders = fetch_symbol_trades_and_orders(sym_list, days_back=180)
    print(f"   Recovered {len(trades)} userTrades, {len(orders)} allOrders.")

    # Save raw JSONs for downstream analysis
    with open(f"{OUT_DIR}/binance_income_raw.json", 'w', encoding='utf-8') as f:
        json.dump(income, f, indent=2)
    with open(f"{OUT_DIR}/binance_trades_raw.json", 'w', encoding='utf-8') as f:
        json.dump(trades, f, indent=2)
    with open(f"{OUT_DIR}/binance_orders_raw.json", 'w', encoding='utf-8') as f:
        json.dump(orders, f, indent=2)

    # Write BINANCE_RAW_MANIFEST.csv
    manifest_rows = [
        {
            'source': 'fapi/v1/income',
            'record_count': len(income),
            'earliest_utc': ts_iso(income[0]['time']) if income else '',
            'latest_utc': ts_iso(income[-1]['time']) if income else '',
            'notes': 'USD-M Futures income (REALIZED_PNL, COMMISSION, FUNDING_FEE, TRANSFER)'
        },
        {
            'source': 'fapi/v1/userTrades',
            'record_count': len(trades),
            'earliest_utc': ts_iso(trades[0]['time']) if trades else '',
            'latest_utc': ts_iso(trades[-1]['time']) if trades else '',
            'notes': f'Queried {len(sym_list)} USDT symbols'
        },
        {
            'source': 'fapi/v1/allOrders',
            'record_count': len(orders),
            'earliest_utc': ts_iso(orders[0]['time']) if orders else '',
            'latest_utc': ts_iso(orders[-1]['time']) if orders else '',
            'notes': f'Queried {len(sym_list)} USDT symbols'
        },
        {
            'source': 'local:data/trade_ledger.json',
            'record_count': len(trade_ledger),
            'earliest_utc': min((x.get('opened_at', '') for x in trade_ledger), default=''),
            'latest_utc': max((x.get('opened_at', '') for x in trade_ledger), default=''),
            'notes': 'Canonical internal bot trade ledger'
        },
        {
            'source': 'local:data/hybrid_ledger.json',
            'record_count': len(hybrid_ledger),
            'earliest_utc': min((x.get('opened_at', '') for x in hybrid_ledger), default=''),
            'latest_utc': max((x.get('opened_at', '') for x in hybrid_ledger), default=''),
            'notes': 'Hybrid user-executed ledger'
        },
        {
            'source': 'local:data/binance_orders.json',
            'record_count': len(binance_orders_local),
            'earliest_utc': min((x.get('created_at', '') for x in binance_orders_local), default=''),
            'latest_utc': max((x.get('created_at', '') for x in binance_orders_local), default=''),
            'notes': 'Local Binance order placement log'
        },
    ]
    with open(f"{OUT_DIR}/BINANCE_RAW_MANIFEST.csv", 'w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=list(manifest_rows[0].keys()))
        w.writeheader()
        w.writerows(manifest_rows)

    # Summarize Nov 10-14, 2026 and Nov 23, 2026
    print("\n--- Nov 10-14, 2026 Income Summary ---")
    nov10_14 = [r for r in income if '2026-11-10' <= ts_iso(r['time'])[:10] <= '2026-11-14']
    by_type = {}
    for r in nov10_14:
        t = r.get('incomeType')
        by_type[t] = by_type.get(t, 0.0) + float(r.get('income', 0))
    print("Count:", len(nov10_14), "By type:", by_type)

    print("\n--- Nov 23, 2026 Summary ---")
    nov23_inc = [r for r in income if ts_iso(r['time'])[:10] == '2026-11-23']
    nov23_trd = [t for t in trades if ts_iso(t['time'])[:10] == '2026-11-23']
    nov23_ord = [o for o in orders if ts_iso(o['time'])[:10] == '2026-11-23']
    nov23_loc = [x for x in binance_orders_local if str(x.get('created_at', ''))[:10] == '2026-11-23']
    nov23_led = [x for x in trade_ledger if str(x.get('opened_at', ''))[:10] == '2026-11-23']
    print(f"Nov 23: income={len(nov23_inc)}, userTrades={len(nov23_trd)}, allOrders={len(nov23_ord)}, local_binance_orders={len(nov23_loc)}, trade_ledger={len(nov23_led)}")


if __name__ == '__main__':
    main()
