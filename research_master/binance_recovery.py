import os
import time
import hmac
import hashlib
import json
import sqlite3
from urllib.parse import urlencode
from datetime import datetime, timezone
import requests
from dotenv import load_dotenv

load_dotenv('.env')

API_KEY = os.getenv('BINANCE_API_KEY', '').strip()
API_SECRET = os.getenv('BINANCE_API_SECRET', '').strip()
TESTNET = os.getenv('BINANCE_TESTNET', 'false').strip().lower() == 'true'

BASE_FAPI = 'https://testnet.binancefuture.com' if TESTNET else 'https://fapi.binance.com'
BASE_DAPI = 'https://testnet.binancefuture.com' if TESTNET else 'https://dapi.binance.com'


def signed_get(base_url: str, path: str, params: dict | None = None):
    params = dict(params or {})
    params['timestamp'] = int(time.time() * 1000)
    params.setdefault('recvWindow', 10000)
    qs = urlencode(params)
    sig = hmac.new(API_SECRET.encode('utf-8'), qs.encode('utf-8'), hashlib.sha256).hexdigest()
    url = f"{base_url}{path}?{qs}&signature={sig}"
    headers = {'X-MBX-APIKEY': API_KEY}
    r = requests.get(url, headers=headers, timeout=15)
    return r.status_code, r.json() if r.text else None


def main():
    print(f"TESTNET={TESTNET}, BASE_FAPI={BASE_FAPI}")
    # 1. Position mode
    code, pos_mode = signed_get(BASE_FAPI, '/fapi/v1/positionSide/dual')
    print("FAPI positionSide/dual:", code, pos_mode)

    # 2. Account info (USD-M)
    code, acct = signed_get(BASE_FAPI, '/fapi/v2/account')
    print("FAPI account:", code, {k: acct.get(k) for k in ['totalWalletBalance', 'totalUnrealizedProfit', 'totalMarginBalance', 'canTrade', 'canDeposit', 'canWithdraw']} if isinstance(acct, dict) else acct)

    # 3. COIN-M check
    code_d, acct_d = signed_get(BASE_DAPI, '/dapi/v1/account')
    print("DAPI account:", code_d, len(acct_d.get('assets', [])) if isinstance(acct_d, dict) else acct_d)

    # 4. Income history (last 7 days & earliest)
    code_inc, inc = signed_get(BASE_FAPI, '/fapi/v1/income', {'limit': 1000})
    print("FAPI income (default):", code_inc, len(inc) if isinstance(inc, list) else inc)
    if isinstance(inc, list) and inc:
        t0 = datetime.fromtimestamp(inc[0]['time'] / 1000, tz=timezone.utc).isoformat()
        t1 = datetime.fromtimestamp(inc[-1]['time'] / 1000, tz=timezone.utc).isoformat()
        print(f"  income range: {t0} -> {t1}")

    # 5. Force orders (liquidations)
    code_fo, fo = signed_get(BASE_FAPI, '/fapi/v1/forceOrders', {'limit': 100})
    print("FAPI forceOrders:", code_fo, len(fo) if isinstance(fo, list) else fo)

    # 6. Local SQLite & telemetry
    if os.path.exists('telemetry/engine_telemetry.jsonl'):
        with open('telemetry/engine_telemetry.jsonl', 'r', encoding='utf-8') as f:
            lines = sum(1 for _ in f)
        print("engine_telemetry.jsonl lines:", lines)
    if os.path.exists('data/execution_observations.sqlite3'):
        conn = sqlite3.connect('data/execution_observations.sqlite3')
        tables = conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        print("execution_observations.sqlite3 tables:", tables)
        for (t,) in tables:
            cnt = conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
            print(f"  {t}: {cnt}")
        conn.close()


if __name__ == '__main__':
    main()
