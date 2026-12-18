import json
import csv
import os
import sqlite3
import random
from datetime import datetime

OUT_DIR = 'research_master/short_sfp_validation'
DB_PATH = 'data/execution_observations.sqlite3'
os.makedirs(OUT_DIR, exist_ok=True)


def bootstrap_ci(vals, n_boot=2000, seed=42):
    if not vals:
        return 0.0, 0.0
    rng = random.Random(seed)
    n = len(vals)
    means = sorted(sum(vals[rng.randrange(n)] for _ in range(n)) / n for _ in range(n_boot))
    return round(means[int(0.025 * n_boot)], 4), round(means[int(0.975 * n_boot)], 4)


def median(vals):
    if not vals:
        return 0.0
    s = sorted(vals)
    m = len(s) // 2
    return round(s[m] if len(s) % 2 == 1 else 0.5 * (s[m - 1] + s[m]), 4)


def main():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row

    # 1. SQLite bars metadata
    meta = conn.execute("SELECT MIN(bar_time), MAX(bar_time), COUNT(*), COUNT(DISTINCT symbol) FROM bars").fetchone()
    tfs = conn.execute("SELECT timeframe, COUNT(*) FROM bars GROUP BY timeframe").fetchall()
    print(f"SQLite bars: min={meta[0]}, max={meta[1]}, total={meta[2]}, symbols={meta[3]}")
    print("Timeframes:", [tuple(r) for r in tfs])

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

    cov_rows = []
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

        bars = conn.execute(
            "SELECT bar_time, high, low FROM bars WHERE symbol = ? AND bar_time >= ? AND bar_time <= ? ORDER BY bar_time ASC",
            (sym, opened[:19], closed[:19])
        ).fetchall()

        if bars and risk > 0 and entry > 0:
            min_low = min(float(b['low']) for b in bars)
            max_high = max(float(b['high']) for b in bars)
            mfe_abs = max(0.0, entry - min_low)
            mae_abs = max(0.0, max_high - entry)
            mfe_pct = 100.0 * mfe_abs / entry
            mae_pct = 100.0 * mae_abs / entry
            mfe_r = mfe_abs / risk
            mae_r = mae_abs / risk
            r_tp1 = any(float(b['low']) <= tp1 for b in bars) if tp1 > 0 else False
            r_sl = any(float(b['high']) >= sl for b in bars) if sl > 0 else False
            ambig = any((float(b['high']) >= sl and float(b['low']) <= tp1) for b in bars) if (sl > 0 and tp1 > 0) else False
            has_bars = True
        else:
            mfe_abs = mae_abs = mfe_pct = mae_pct = mfe_r = mae_r = None
            r_tp1 = r_sl = ambig = None
            has_bars = False

        cov_rows.append({
            'id': tid, 'symbol': sym, 'period': period, 'has_bars': has_bars, 'bar_count': len(bars),
            'risk_pct': round(risk_pct, 4), 'mfe_abs': mfe_abs, 'mae_abs': mae_abs,
            'mfe_pct': round(mfe_pct, 4) if mfe_pct is not None else None,
            'mae_pct': round(mae_pct, 4) if mae_pct is not None else None,
            'mfe_r': round(mfe_r, 4) if mfe_r is not None else None,
            'mae_r': round(mae_r, 4) if mae_r is not None else None,
            'reached_tp1': r_tp1, 'reached_sl': r_sl, 'ambiguous': ambig,
            'net_r': round(float(t.get('net_r', 0)), 4)
        })

    conn.close()

    with open(f'{OUT_DIR}/TRADE_COVERAGE_AUDIT.csv', 'w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=list(cov_rows[0].keys()))
        w.writeheader()
        w.writerows(cov_rows)

    # INITIAL_RISK_COMPARISON.csv
    risk_rows = []
    for p in ['PRE_NOV_15', 'POST_NOV_15']:
        sub = [r for r in cov_rows if r['period'] == p]
        rp = [r['risk_pct'] for r in sub]
        ci_l, ci_h = bootstrap_ci(rp)
        risk_rows.append({
            'period': p, 'n': len(sub),
            'mean_risk_pct': round(sum(rp) / len(rp), 4),
            'median_risk_pct': median(rp),
            'ci_low': ci_l, 'ci_high': ci_h
        })
    with open(f'{OUT_DIR}/INITIAL_RISK_COMPARISON.csv', 'w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=list(risk_rows[0].keys()))
        w.writeheader()
        w.writerows(risk_rows)

    # MFE_MAE_MULTI_NORMALIZATION.csv
    norm_rows = []
    for p in ['PRE_NOV_15', 'POST_NOV_15']:
        sub = [r for r in cov_rows if r['period'] == p and r['has_bars']]
        for metric_key in ['mfe_pct', 'mae_pct', 'mfe_r', 'mae_r']:
            vals = [r[metric_key] for r in sub]
            ci_l, ci_h = bootstrap_ci(vals)
            norm_rows.append({
                'period': p, 'metric': metric_key, 'n': len(vals),
                'mean': round(sum(vals) / len(vals), 4),
                'median': median(vals),
                'ci_low': ci_l, 'ci_high': ci_h
            })
    with open(f'{OUT_DIR}/MFE_MAE_MULTI_NORMALIZATION.csv', 'w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=list(norm_rows[0].keys()))
        w.writeheader()
        w.writerows(norm_rows)

    # TP_SL_DENOMINATOR_AUDIT.csv
    den_rows = []
    for p in ['PRE_NOV_15', 'POST_NOV_15']:
        all_sub = [r for r in cov_rows if r['period'] == p]
        bar_sub = [r for r in all_sub if r['has_bars']]
        tp1_num = sum(1 for r in bar_sub if r['reached_tp1'])
        sl_num = sum(1 for r in bar_sub if r['reached_sl'])
        amb_num = sum(1 for r in bar_sub if r['ambiguous'])
        den_rows.append({
            'period': p, 'total_trades': len(all_sub), 'eligible_with_bars': len(bar_sub),
            'missing_bars': len(all_sub) - len(bar_sub),
            'tp1_reached': tp1_num, 'tp1_rate_pct': round(100.0 * tp1_num / len(bar_sub), 2),
            'sl_reached': sl_num, 'sl_rate_pct': round(100.0 * sl_num / len(bar_sub), 2),
            'ambiguous_candles': amb_num
        })
    with open(f'{OUT_DIR}/TP_SL_DENOMINATOR_AUDIT.csv', 'w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=list(den_rows[0].keys()))
        w.writeheader()
        w.writerows(den_rows)

    print("=== MULTI-NORMALIZATION RESULTS ===")
    for r in norm_rows:
        print(r)
    print("=== DENOMINATOR AUDIT ===")
    for r in den_rows:
        print(r)


if __name__ == '__main__':
    main()
