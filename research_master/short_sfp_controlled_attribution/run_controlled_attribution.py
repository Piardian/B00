import json
import csv
import os
import sqlite3
from datetime import datetime, timedelta
from collections import defaultdict

OUT_DIR = 'research_master/short_sfp_controlled_attribution'
DB_PATH = 'data/execution_observations.sqlite3'
os.makedirs(OUT_DIR, exist_ok=True)


def parse_dt(s):
    if not s:
        return None
    try:
        return datetime.fromisoformat(str(s).replace('Z', '+00:00'))
    except Exception:
        return None


def main():
    with open('data/trade_ledger.json', 'r', encoding='utf-8') as f:
        raw = json.load(f)

    clean = [
        t for t in raw
        if t.get('status') == 'CLOSED' and t.get('net_r') is not None
        and abs(float(t['net_r'])) <= 20.0 and not str(t.get('id', '')).startswith('ORPHAN_')
    ]
    short_sfp = [
        t for t in clean
        if str(t.get('direction', '')).upper() == 'SHORT' and 'SFP' in str(t.get('strategy', '')).upper()
    ]
    short_sfp.sort(key=lambda x: str(x.get('opened_at') or ''))

    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row

    dur_rows = []
    stop_rows = []
    atr_rows = []
    missing_rows = []
    horizon_data = {h: {'PRE_NOV_15': [], 'POST_NOV_15': []} for h in [1, 5, 15, 30, 60, 120]}

    for t in short_sfp:
        tid = t.get('id', '')
        sym = t.get('symbol', '')
        opened = str(t.get('opened_at', ''))
        closed = str(t.get('closed_at', ''))
        period = 'POST_NOV_15' if opened[:10] >= '2026-11-15' else 'PRE_NOV_15'
        dt_o = parse_dt(opened)
        dt_c = parse_dt(closed)
        dur_min = (dt_c - dt_o).total_seconds() / 60.0 if (dt_o and dt_c) else 0.0

        entry = float(t.get('entry', 0) or 0)
        sl = float(t.get('original_sl', 0) or 0)
        risk = abs(sl - entry)
        stop_pct = (100.0 * risk / entry) if entry > 0 else 0.0
        net_r = float(t.get('net_r', 0) or 0)

        # 1m bars for fixed-time horizons
        bars_1m = conn.execute(
            "SELECT DISTINCT bar_time, high, low FROM bars WHERE symbol = ? AND timeframe = '1m' AND bar_time >= ? AND bar_time <= ? ORDER BY bar_time ASC",
            (sym, opened[:19], closed[:19])
        ).fetchall()

        # Entry ATR% from last 14 completed 1h bars <= opened_at
        bars_1h = conn.execute(
            "SELECT high, low, close FROM bars WHERE symbol = ? AND timeframe = '1h' AND bar_time <= ? ORDER BY bar_time DESC LIMIT 15",
            (sym, opened[:19])
        ).fetchall()
        atr_pct = None
        if len(bars_1h) >= 14 and entry > 0:
            trs = [float(b['high']) - float(b['low']) for b in bars_1h[:14]]
            atr_pct = 100.0 * (sum(trs) / len(trs)) / entry

        dur_rows.append({
            'id': tid, 'symbol': sym, 'period': period, 'dur_min': round(dur_min, 1),
            'bars_1m_count': len(bars_1m), 'atr_1h_pct': round(atr_pct, 4) if atr_pct is not None else None
        })

        stop_rows.append({
            'id': tid, 'symbol': sym, 'period': period, 'entry': entry, 'original_sl': sl,
            'stop_pct': round(stop_pct, 4), 'net_r': round(net_r, 4)
        })

        if not bars_1m:
            missing_rows.append({'id': tid, 'symbol': sym, 'period': period, 'opened_at': opened, 'net_r': round(net_r, 4), 'status': 'NO_1M_BARS'})
            continue

        # Fixed-time horizons
        for h in [1, 5, 15, 30, 60, 120]:
            if dur_min >= h and dt_o is not None:
                cutoff = (dt_o + timedelta(minutes=h)).strftime('%Y-%m-%dT%H:%M:%S')
                sub_b = [b for b in bars_1m if str(b['bar_time'])[:19] <= cutoff]
                if sub_b and entry > 0:
                    mae_p = 100.0 * max(0.0, max(float(b['high']) for b in sub_b) - entry) / entry
                    mfe_p = 100.0 * max(0.0, entry - min(float(b['low']) for b in sub_b)) / entry
                    horizon_data[h][period].append((mae_p, mfe_p))

        # Full-trade ATR-normalized MAE
        full_mae_pct = 100.0 * max(0.0, max(float(b['high']) for b in bars_1m) - entry) / entry if entry > 0 else 0.0
        mae_atr = (full_mae_pct / atr_pct) if (atr_pct and atr_pct > 0) else None
        atr_rows.append({
            'id': tid, 'symbol': sym, 'period': period,
            'atr_1h_pct': round(atr_pct, 4) if atr_pct is not None else None,
            'full_mae_pct': round(full_mae_pct, 4),
            'mae_in_atr': round(mae_atr, 4) if mae_atr is not None else None
        })

    conn.close()

    def write_csv(fn, rows):
        if not rows:
            return
        with open(f'{OUT_DIR}/{fn}', 'w', newline='', encoding='utf-8') as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
            w.writeheader()
            w.writerows(rows)

    write_csv('TRADE_DURATION_AND_TIMEFRAME_AUDIT.csv', dur_rows)
    write_csv('ACTUAL_STOP_RECONSTRUCTION.csv', stop_rows)
    write_csv('ATR_NORMALIZED_EXCURSIONS.csv', atr_rows)
    write_csv('MISSING_TRADE_RECOVERY.csv', missing_rows)

    # FIXED_TIME_MFE_MAE.csv
    ft_rows = []
    for h in [1, 5, 15, 30, 60, 120]:
        for p in ['PRE_NOV_15', 'POST_NOV_15']:
            vals = horizon_data[h][p]
            n = len(vals)
            ft_rows.append({
                'horizon_min': h, 'period': p, 'n': n,
                'mean_mae_pct': round(sum(v[0] for v in vals) / n, 4) if n else None,
                'mean_mfe_pct': round(sum(v[1] for v in vals) / n, 4) if n else None,
            })
    write_csv('FIXED_TIME_MFE_MAE.csv', ft_rows)

    # SYMBOL_MATCHED_COMPARISON.csv
    pre_syms = {r['symbol'] for r in atr_rows if r['period'] == 'PRE_NOV_15'}
    post_syms = {r['symbol'] for r in atr_rows if r['period'] == 'POST_NOV_15'}
    matched_syms = pre_syms & post_syms
    sym_comp = []
    for label, pred in [('ALL_WITH_1M_BARS', lambda r: True), ('MATCHED_SYMBOLS_ONLY', lambda r: r['symbol'] in matched_syms)]:
        for p in ['PRE_NOV_15', 'POST_NOV_15']:
            sub = [r for r in atr_rows if r['period'] == p and pred(r)]
            n = len(sub)
            sym_comp.append({
                'cohort': label, 'period': p, 'n': n,
                'mean_mae_pct': round(sum(r['full_mae_pct'] for r in sub) / n, 4) if n else None
            })
    write_csv('SYMBOL_MATCHED_COMPARISON.csv', sym_comp)

    print("=== FIXED-TIME MAE% / MFE% ===")
    for r in ft_rows:
        print(r)
    print("=== SYMBOL MATCHED COMPARISON ===")
    for r in sym_comp:
        print(r)
    for p in ['PRE_NOV_15', 'POST_NOV_15']:
        sub_a = [r['mae_in_atr'] for r in atr_rows if r['period'] == p and r['mae_in_atr'] is not None]
        print(f"ATR-normalized MAE ({p}, n={len(sub_a)}): mean={sum(sub_a)/len(sub_a):.3f}x ATR")


if __name__ == '__main__':
    main()
