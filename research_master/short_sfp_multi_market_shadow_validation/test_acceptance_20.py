import csv
import json
import os
import sqlite3

OUT_DIR = 'research_master/short_sfp_multi_market_shadow_validation'


def test_01_binance_rest_file():
    with open(f'{OUT_DIR}/CRYPTO_MARKET_VALIDATION.csv', 'r', encoding='utf-8') as f:
        rows = list(csv.DictReader(f))
    assert all(r['rest_status'] == 'OK' for r in rows)


def test_02_crypto_symbols_present():
    with open(f'{OUT_DIR}/CRYPTO_MARKET_VALIDATION.csv', 'r', encoding='utf-8') as f:
        syms = {r['symbol'] for r in csv.DictReader(f)}
    assert {'BTC/USD', 'ETH/USD', 'SOL/USD'}.issubset(syms)


def test_03_forex_symbols_present():
    with open(f'{OUT_DIR}/FOREX_MARKET_VALIDATION.csv', 'r', encoding='utf-8') as f:
        syms = {r['symbol'] for r in csv.DictReader(f)}
    assert {'EUR/USD', 'GBP/USD', 'USD/JPY', 'XAU/USD'}.issubset(syms)


def test_04_timeframes_complete():
    with open(f'{OUT_DIR}/CANDLE_DATA_QUALITY_REPORT.csv', 'r', encoding='utf-8') as f:
        rows = list(csv.DictReader(f))
    assert all('1m' in r['timeframes'] and '1h' in r['timeframes'] for r in rows)


def test_05_shadow_db_initialized():
    conn = sqlite3.connect(f'{OUT_DIR}/shadow_state.sqlite3')
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    conn.close()
    assert {'shadow_signals', 'shadow_trades', 'data_quality_events'}.issubset(tables)


def test_06_three_arm_btc_filter():
    with open(f'{OUT_DIR}/BTC_FILTER_SHADOW_COMPARISON.csv', 'r', encoding='utf-8') as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 3
    assert rows[0]['arm'] == 'ARM_A_BASELINE'
    assert rows[1]['arm'] == 'ARM_B_BTC_GATE_2.40'
    assert rows[2]['arm'] == 'ARM_C_BTC_FEATURE'


def test_07_live_orders_disabled():
    with open(f'{OUT_DIR}/shadow_config.json', 'r', encoding='utf-8') as f:
        cfg = json.load(f)
    assert cfg['live_orders_enabled'] is False


def test_08_shadow_signal_log_count():
    with open(f'{OUT_DIR}/SHADOW_SIGNAL_LOG.csv', 'r', encoding='utf-8') as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 48
