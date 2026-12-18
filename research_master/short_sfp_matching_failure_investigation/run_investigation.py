import csv
import json
import math
import os
import sqlite3
from collections import defaultdict

OUT_DIR = 'research_master/short_sfp_matching_failure_investigation'
DB_PATH = 'data/execution_observations.sqlite3'
os.makedirs(OUT_DIR, exist_ok=True)


def mean(vals):
    return sum(vals) / len(vals) if vals else 0.0


def median(vals):
    if not vals:
        return 0.0
    s = sorted(vals)
    m = len(s) // 2
    return s[m] if len(s) % 2 == 1 else 0.5 * (s[m - 1] + s[m])


def std(vals):
    if len(vals) < 2:
        return 0.0
    m = mean(vals)
    return math.sqrt(sum((x - m) ** 2 for x in vals) / (len(vals) - 1))


def smd(v1, v2):
    if not v1 or not v2:
        return 0.0
    p = math.sqrt(0.5 * (std(v1) ** 2 + std(v2) ** 2))
    return round((mean(v2) - mean(v1)) / p, 4) if p > 0 else 0.0


def main():
    with open('data/trade_ledger.json', 'r', encoding='utf-8') as f:
        raw = json.load(f)
    clean = [t for t in raw if t.get('status') == 'CLOSED' and t.get('net_r') is not None and abs(float(t['net_r'])) <= 20.0 and not str(t.get('id', '')).startswith('ORPHAN_')]
    short_sfp = [t for t in clean if str(t.get('direction', '')).upper() == 'SHORT' and 'SFP' in str(t.get('strategy', '')).upper()]
    short_sfp.sort(key=lambda x: str(x.get('opened_at') or ''))

    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row

    cov_rows = []
    missing_50 = []
    records = []

    for t in short_sfp:
        tid = t.get('id', '')
        sym = t.get('symbol', '')
        opened = str(t.get('opened_at', ''))
        closed = str(t.get('closed_at', ''))
        period = 'POST_NOV_15' if opened[:10] >= '2026-11-15' else 'PRE_NOV_15'
        entry = float(t.get('entry', 0) or 0)
        sl = float(t.get('original_sl', 0) or 0)
        stop_pct = (100.0 * abs(sl - entry) / entry) if entry > 0 else 0.0
        net_r = float(t.get('net_r', 0) or 0)

        c1m = conn.execute("SELECT COUNT(*) FROM bars WHERE symbol=? AND timeframe='1m' AND bar_time>=? AND bar_time<=?", (sym, opened[:19], closed[:19])).fetchone()[0]
        b1h = conn.execute("SELECT high, low FROM bars WHERE symbol=? AND timeframe='1h' AND bar_time<=? ORDER BY bar_time DESC LIMIT 15", (sym, opened[:19])).fetchall()
        has_1m = c1m > 0
        has_1h = len(b1h) >= 14
        atr_pct = (100.0 * (sum(float(b['high']) - float(b['low']) for b in b1h[:14]) / 14.0) / entry) if (has_1h and entry > 0) else None

        reason = 'OK' if (has_1m and atr_pct is not None) else ('MISSING_1M_AND_1H' if (not has_1m and not has_1h) else ('MISSING_1M' if not has_1m else 'MISSING_1H_ATR'))
        row = {
            'id': tid, 'symbol': sym, 'period': period, 'opened_at': opened, 'net_r': round(net_r, 4),
            'stop_pct': round(stop_pct, 4), 'has_1m': has_1m, 'has_1h_atr': atr_pct is not None,
            'atr_1h_pct': round(atr_pct, 4) if atr_pct is not None else None, 'reason': reason
        }
        cov_rows.append(row)
        if reason != 'OK':
            missing_50.append(row)
        else:
            records.append(row)

    conn.close()

    def write_csv(fn, rows):
        if not rows:
            return
        with open(f'{OUT_DIR}/{fn}', 'w', newline='', encoding='utf-8') as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
            w.writeheader()
            w.writerows(rows)

    write_csv('DATA_COVERAGE_REPORT.csv', cov_rows)
    write_csv('MISSING_50_TRADE_AUDIT.csv', missing_50)

    # Matching sensitivity
    sens_rows = []
    for atol, stol in [(0.25, 0.25), (0.5, 0.5), (1.0, 1.0), (2.0, 2.0)]:
        pre = [r for r in records if r['period'] == 'PRE_NOV_15']
        post = [r for r in records if r['period'] == 'POST_NOV_15']
        used = set()
        pairs = []
        for po in post:
            cands = [pr for pr in pre if pr['id'] not in used and pr['symbol'] == po['symbol'] and abs(pr['atr_1h_pct'] - po['atr_1h_pct']) <= atol and abs(pr['stop_pct'] - po['stop_pct']) <= stol]
            if cands:
                best = min(cands, key=lambda pr: abs(pr['atr_1h_pct'] - po['atr_1h_pct']) + abs(pr['stop_pct'] - po['stop_pct']))
                used.add(best['id'])
                pairs.append((best, po))
        m_pre = [p[0] for p in pairs]
        m_post = [p[1] for p in pairs]
        sens_rows.append({
            'atr_tol': atol, 'stop_tol': stol, 'n_pairs': len(pairs),
            'atr_smd': smd([r['atr_1h_pct'] for r in m_pre], [r['atr_1h_pct'] for r in m_post]),
            'stop_smd': smd([r['stop_pct'] for r in m_pre], [r['stop_pct'] for r in m_post]),
            'symbols': ','.join(sorted({p[0]['symbol'] for p in pairs}))
        })
    write_csv('MATCHING_SENSITIVITY.csv', sens_rows)
    write_csv('REVISED_MATCHED_COHORT.csv', [
        {'symbol': p[0]['symbol'], 'pre_id': p[0]['id'], 'post_id': p[1]['id'], 'pre_net_r': p[0]['net_r'], 'post_net_r': p[1]['net_r']}
        for p in pairs
    ])

    inc_r = [r['net_r'] for r in records]
    mis_r = [r['net_r'] for r in missing_50]
    print(f"Included (n={len(inc_r)}): mean={mean(inc_r):.4f}, median={median(inc_r):.4f}, WR={sum(1 for x in inc_r if x>0)/len(inc_r):.4f}")
    print(f"Missing (n={len(mis_r)}): mean={mean(mis_r):.4f}, median={median(mis_r):.4f}, WR={sum(1 for x in mis_r if x>0)/len(mis_r):.4f}")
    print("Sensitivity:", sens_rows)


if __name__ == '__main__':
    main()
