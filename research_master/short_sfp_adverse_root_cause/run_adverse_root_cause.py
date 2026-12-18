import json
import csv
import os
import sqlite3
import random
from collections import defaultdict

OUT_DIR = 'research_master/short_sfp_adverse_root_cause'
DB_PATH = 'data/execution_observations.sqlite3'
os.makedirs(OUT_DIR, exist_ok=True)


def median(vals):
    if not vals:
        return 0.0
    s = sorted(vals)
    m = len(s) // 2
    return round(s[m] if len(s) % 2 == 1 else 0.5 * (s[m - 1] + s[m]), 4)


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

    all_114 = []
    missing_21 = []
    mae_recalc = []
    early_rows = []
    stop_rows = []

    for t in short_sfp:
        tid = t.get('id', '')
        sym = t.get('symbol', '')
        opened = str(t.get('opened_at', ''))
        closed = str(t.get('closed_at', ''))
        period = 'POST_NOV_15' if opened[:10] >= '2026-11-15' else 'PRE_NOV_15'
        entry = float(t.get('entry', 0) or 0)
        sl = float(t.get('original_sl', 0) or 0)
        tp1 = float(t.get('tp1', 0) or 0)
        risk = abs(sl - entry)
        risk_pct = (100.0 * risk / entry) if entry > 0 else 0.0
        net_r = float(t.get('net_r', 0) or 0)

        bars = conn.execute(
            "SELECT DISTINCT bar_time, high, low FROM bars WHERE symbol = ? AND bar_time >= ? AND bar_time <= ? ORDER BY bar_time ASC",
            (sym, opened[:19], closed[:19])
        ).fetchall()

        has_bars = len(bars) > 0 and risk > 0 and entry > 0
        excl_reason = '' if has_bars else ('CANDLE_DATA_MISSING' if len(bars) == 0 else 'INVALID_TRADE_RECORD')

        all_114.append({
            'id': tid, 'symbol': sym, 'period': period, 'opened_at': opened, 'closed_at': closed,
            'entry': entry, 'original_sl': sl, 'risk_pct': round(risk_pct, 4), 'net_r': round(net_r, 4),
            'close_reason': t.get('close_reason', ''), 'has_bars': has_bars, 'bar_count': len(bars),
            'exclusion_reason': excl_reason
        })

        if not has_bars:
            missing_21.append({
                'id': tid, 'symbol': sym, 'period': period, 'opened_at': opened,
                'net_r': round(net_r, 4), 'close_reason': t.get('close_reason', ''),
                'classification': excl_reason
            })
        else:
            highs = [float(b['high']) for b in bars]
            lows = [float(b['low']) for b in bars]
            max_h = max(highs)
            mae_abs = max(0.0, max_h - entry)
            mae_pct = 100.0 * mae_abs / entry
            mae_r = mae_abs / risk
            reached_sl = max_h >= sl
            beyond_sl = max_h > sl

            mae_recalc.append({
                'id': tid, 'symbol': sym, 'period': period, 'mae_abs': round(mae_abs, 6),
                'mae_pct': round(mae_pct, 4), 'mae_r': round(mae_r, 4), 'risk_pct': round(risk_pct, 4),
                'net_r': round(net_r, 4)
            })
            stop_rows.append({
                'id': tid, 'symbol': sym, 'period': period, 'risk_pct': round(risk_pct, 4),
                'mae_pct': round(mae_pct, 4), 'reached_sl': reached_sl, 'beyond_sl': beyond_sl
            })

            # Early adverse movement (first 1, 3, 5, 10 bars)
            def early_mae(k):
                sub_h = max(highs[:k])
                return round(100.0 * max(0.0, sub_h - entry) / entry, 4)

            early_rows.append({
                'id': tid, 'symbol': sym, 'period': period, 'bar_count': len(bars),
                'mae_pct_1': early_mae(1), 'mae_pct_3': early_mae(3),
                'mae_pct_5': early_mae(5), 'mae_pct_10': early_mae(10),
                'full_mae_pct': round(mae_pct, 4)
            })

    conn.close()

    def write_csv(fn, rows):
        if not rows:
            return
        with open(f'{OUT_DIR}/{fn}', 'w', newline='', encoding='utf-8') as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
            w.writeheader()
            w.writerows(rows)

    write_csv('ALL_114_TRADE_COVERAGE.csv', all_114)
    write_csv('MISSING_21_TRADE_AUDIT.csv', missing_21)
    write_csv('INDEPENDENT_MAE_RECALCULATION.csv', mae_recalc)
    write_csv('STOP_DISTANCE_ANALYSIS.csv', stop_rows)
    write_csv('EARLY_ADVERSE_MOVEMENT.csv', early_rows)

    # MAE_NORMALIZATION_COMPARISON.csv
    norm_comp = []
    for p in ['PRE_NOV_15', 'POST_NOV_15']:
        sub = [r for r in mae_recalc if r['period'] == p]
        for k in ['mae_pct', 'mae_r', 'risk_pct']:
            vals = [r[k] for r in sub]
            norm_comp.append({'period': p, 'metric': k, 'n': len(vals), 'mean': round(sum(vals)/len(vals), 4), 'median': median(vals)})
    write_csv('MAE_NORMALIZATION_COMPARISON.csv', norm_comp)

    # VOLATILITY_AND_SYMBOL_ATTRIBUTION.csv (within-symbol where n >= 2 in both)
    sym_buckets = defaultdict(lambda: {'PRE_NOV_15': [], 'POST_NOV_15': []})
    for r in mae_recalc:
        sym_buckets[r['symbol']][r['period']].append(r['mae_pct'])
    sym_attr = []
    for sym, d in sorted(sym_buckets.items()):
        if d['PRE_NOV_15'] or d['POST_NOV_15']:
            sym_attr.append({
                'symbol': sym,
                'pre_n': len(d['PRE_NOV_15']),
                'pre_mean_mae_pct': round(sum(d['PRE_NOV_15'])/len(d['PRE_NOV_15']), 4) if d['PRE_NOV_15'] else None,
                'post_n': len(d['POST_NOV_15']),
                'post_mean_mae_pct': round(sum(d['POST_NOV_15'])/len(d['POST_NOV_15']), 4) if d['POST_NOV_15'] else None,
            })
    write_csv('VOLATILITY_AND_SYMBOL_ATTRIBUTION.csv', sym_attr)

    # Print key summaries
    inc_r = [r['net_r'] for r in all_114 if r['has_bars']]
    exc_r = [r['net_r'] for r in all_114 if not r['has_bars']]
    print(f"Included (93): mean_net_r={sum(inc_r)/len(inc_r):.4f}; Missing (21): mean_net_r={sum(exc_r)/len(exc_r):.4f}")
    for p in ['PRE_NOV_15', 'POST_NOV_15']:
        sub_e = [r for r in early_rows if r['period'] == p]
        print(f"Early MAE% ({p}, n={len(sub_e)}): bar1={sum(r['mae_pct_1'] for r in sub_e)/len(sub_e):.4f}%, bar3={sum(r['mae_pct_3'] for r in sub_e)/len(sub_e):.4f}%, bar5={sum(r['mae_pct_5'] for r in sub_e)/len(sub_e):.4f}%, full={sum(r['full_mae_pct'] for r in sub_e)/len(sub_e):.4f}%")


if __name__ == '__main__':
    main()
