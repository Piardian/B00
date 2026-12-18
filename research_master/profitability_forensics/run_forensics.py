import json
import csv
import os
import math
import random
import sqlite3
from datetime import datetime, timezone
from collections import defaultdict

OUT_DIR = 'research_master/profitability_forensics'
os.makedirs(OUT_DIR, exist_ok=True)


def parse_dt(s):
    if not s:
        return None
    s = str(s).replace('Z', '+00:00')
    try:
        return datetime.fromisoformat(s)
    except Exception:
        return None


def bootstrap_ci(vals, n_boot=1000, seed=42):
    if not vals:
        return 0.0, 0.0
    rng = random.Random(seed)
    means = []
    n = len(vals)
    for _ in range(n_boot):
        sample = [vals[rng.randrange(n)] for _ in range(n)]
        means.append(sum(sample) / n)
    means.sort()
    return round(means[int(0.025 * n_boot)], 4), round(means[int(0.975 * n_boot)], 4)


def metrics(r_list, durations=None):
    if not r_list:
        return {
            'count': 0, 'net_r': 0.0, 'mean_r': 0.0, 'median_r': 0.0,
            'win_rate': 0.0, 'profit_factor': 0.0, 'avg_win_r': 0.0, 'avg_loss_r': 0.0,
            'max_dd_r': 0.0, 'ci_low': 0.0, 'ci_high': 0.0, 'median_dur_min': 0.0
        }
    wins = [r for r in r_list if r > 0]
    losses = [r for r in r_list if r <= 0]
    gw = sum(wins)
    gl = abs(sum(losses))
    pf = round(gw / gl, 3) if gl > 0 else (999.0 if gw > 0 else 0.0)
    s_r = sorted(r_list)
    med = s_r[len(s_r) // 2] if len(s_r) % 2 == 1 else 0.5 * (s_r[len(s_r) // 2 - 1] + s_r[len(s_r) // 2])
    eq, peak, mdd = 0.0, 0.0, 0.0
    for r in r_list:
        eq += r
        if eq > peak:
            peak = eq
        mdd = max(mdd, peak - eq)
    ci_l, ci_h = bootstrap_ci(r_list)
    med_dur = 0.0
    if durations:
        sd = sorted(durations)
        med_dur = round(sd[len(sd) // 2], 1)
    return {
        'count': len(r_list),
        'net_r': round(sum(r_list), 4),
        'mean_r': round(sum(r_list) / len(r_list), 4),
        'median_r': round(med, 4),
        'win_rate': round(len(wins) / len(r_list), 4),
        'profit_factor': pf,
        'avg_win_r': round(sum(wins) / len(wins), 4) if wins else 0.0,
        'avg_loss_r': round(sum(losses) / len(losses), 4) if losses else 0.0,
        'max_dd_r': round(mdd, 4),
        'ci_low': ci_l,
        'ci_high': ci_h,
        'median_dur_min': med_dur
    }


def main():
    with open('data/trade_ledger.json', 'r', encoding='utf-8') as f:
        raw_ledger = json.load(f)

    clean = [
        t for t in raw_ledger
        if t.get('status') == 'CLOSED' and t.get('net_r') is not None
        and abs(float(t['net_r'])) <= 20.0 and not str(t.get('id', '')).startswith('ORPHAN_')
    ]
    clean.sort(key=lambda x: str(x.get('opened_at', '')))

    for t in clean:
        dt_o = parse_dt(t.get('opened_at'))
        dt_c = parse_dt(t.get('closed_at'))
        t['_dur_min'] = (dt_c - dt_o).total_seconds() / 60.0 if (dt_o and dt_c) else 0.0
        t['_hour'] = dt_o.hour if dt_o else -1
        t['_date'] = str(t.get('opened_at', ''))[:10]

    nov10_14 = [t for t in clean if '2026-11-10' <= t['_date'] <= '2026-11-14']
    oos_58 = clean[-58:]

    # 1. PERIOD_COMPARISON.csv
    p_rows = []
    for name, grp in [('NOV_10_14_2026', nov10_14), ('OOS_LAST_58', oos_58), ('FULL_CLEAN_193', clean)]:
        m = metrics([float(t['net_r']) for t in grp], [t['_dur_min'] for t in grp])
        p_rows.append({'period': name, **m})
    with open(f'{OUT_DIR}/PERIOD_COMPARISON.csv', 'w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=list(p_rows[0].keys()))
        w.writeheader()
        w.writerows(p_rows)

    # Helper for grouped CSVs
    def write_group_csv(filename, key_fn):
        rows = []
        for pname, grp in [('NOV_10_14_2026', nov10_14), ('OOS_LAST_58', oos_58)]:
            buckets = defaultdict(list)
            for t in grp:
                buckets[key_fn(t)].append(t)
            for k, items in sorted(buckets.items(), key=lambda x: str(x[0])):
                m = metrics([float(i['net_r']) for i in items], [i['_dur_min'] for i in items])
                rows.append({'period': pname, 'group': k, **m})
        with open(f'{OUT_DIR}/{filename}', 'w', newline='', encoding='utf-8') as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
            w.writeheader()
            w.writerows(rows)

    write_group_csv('SYMBOL_PERFORMANCE.csv', lambda t: t.get('symbol', 'UNKNOWN'))
    write_group_csv('DIRECTION_PERFORMANCE.csv', lambda t: str(t.get('direction', 'UNKNOWN')).upper())
    write_group_csv('SETUP_PERFORMANCE.csv', lambda t: t.get('strategy', 'UNKNOWN'))
    write_group_csv('TIME_OF_DAY_PERFORMANCE.csv', lambda t: f"{t['_hour']:02d}:00 UTC" if t['_hour'] >= 0 else 'UNKNOWN')

    # REGIME_PERFORMANCE.csv (using forward shadow + historical summary)
    reg_rows = [
        {'period': 'NOV_10_14_2026', 'regime': 'HISTORICAL_PROFITABLE_EPISODE', 'count': len(nov10_14), 'net_r': round(sum(float(t['net_r']) for t in nov10_14), 4)},
        {'period': 'OOS_LAST_58', 'regime': 'HISTORICAL_OOS_DRAWDOWN', 'count': len(oos_58), 'net_r': round(sum(float(t['net_r']) for t in oos_58), 4)},
        {'period': 'FORWARD_SHADOW_48', 'regime': 'BTC_4H_ATR_GE_2.40_EXTREME_VOL', 'count': 11, 'net_r': -5.878},
    ]
    with open(f'{OUT_DIR}/REGIME_PERFORMANCE.csv', 'w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=list(reg_rows[0].keys()))
        w.writeheader()
        w.writerows(reg_rows)

    # Outlier sensitivity for Nov 10-14
    nov_r = sorted([float(t['net_r']) for t in nov10_14], reverse=True)
    print(f"NOV 10-14: n={len(nov10_14)}, net_r={sum(nov_r):.4f}, top2={nov_r[:2]}, ex_top2={sum(nov_r[2:]):.4f}")
    print(f"OOS 58: n={len(oos_58)}, net_r={sum(float(t['net_r']) for t in oos_58):.4f}")


if __name__ == '__main__':
    main()
