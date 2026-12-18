import json
import csv
import os
import math
import random
from datetime import datetime
from collections import defaultdict

OUT_DIR = 'research_master/edge_survival_investigation'
os.makedirs(OUT_DIR, exist_ok=True)


def bootstrap_ci(vals, n_boot=2000, seed=42, block_size=1):
    if not vals:
        return 0.0, 0.0
    rng = random.Random(seed)
    n = len(vals)
    means = []
    if block_size <= 1:
        for _ in range(n_boot):
            sample = [vals[rng.randrange(n)] for _ in range(n)]
            means.append(sum(sample) / n)
    else:
        num_blocks = max(1, math.ceil(n / block_size))
        for _ in range(n_boot):
            sample = []
            for _ in range(num_blocks):
                start = rng.randrange(n)
                for j in range(block_size):
                    sample.append(vals[(start + j) % n])
            sample = sample[:n]
            means.append(sum(sample) / len(sample))
    means.sort()
    return round(means[int(0.025 * n_boot)], 4), round(means[int(0.975 * n_boot)], 4)


def calc_metrics(r_list):
    if not r_list:
        return {
            'count': 0, 'total_r': 0.0, 'mean_r': 0.0, 'median_r': 0.0,
            'win_rate': 0.0, 'profit_factor': 0.0, 'avg_win_r': 0.0,
            'avg_loss_r': 0.0, 'max_dd_r': 0.0, 'ci_low': 0.0, 'ci_high': 0.0
        }
    wins = [r for r in r_list if r > 0]
    losses = [r for r in r_list if r <= 0]
    gw = sum(wins)
    gl = abs(sum(losses))
    pf = round(gw / gl, 3) if gl > 0 else (999.0 if gw > 0 else 0.0)
    sr = sorted(r_list)
    med = sr[len(sr) // 2] if len(sr) % 2 == 1 else 0.5 * (sr[len(sr) // 2 - 1] + sr[len(sr) // 2])
    eq, peak, mdd = 0.0, 0.0, 0.0
    for r in r_list:
        eq += r
        if eq > peak:
            peak = eq
        mdd = max(mdd, peak - eq)
    ci_l, ci_h = bootstrap_ci(r_list)
    return {
        'count': len(r_list),
        'total_r': round(sum(r_list), 4),
        'mean_r': round(sum(r_list) / len(r_list), 4),
        'median_r': round(med, 4),
        'win_rate': round(len(wins) / len(r_list), 4),
        'profit_factor': pf,
        'avg_win_r': round(sum(wins) / len(wins), 4) if wins else 0.0,
        'avg_loss_r': round(sum(losses) / len(losses), 4) if losses else 0.0,
        'max_dd_r': round(mdd, 4),
        'ci_low': ci_l,
        'ci_high': ci_h
    }


def main():
    with open('data/trade_ledger.json', 'r', encoding='utf-8') as f:
        raw = json.load(f)

    clean = [
        t for t in raw
        if t.get('status') == 'CLOSED' and t.get('net_r') is not None
        and abs(float(t['net_r'])) <= 20.0 and not str(t.get('id', '')).startswith('ORPHAN_')
    ]
    clean.sort(key=lambda x: str(x.get('opened_at', '')))

    nov10_14 = [t for t in clean if '2026-11-10' <= str(t.get('opened_at', ''))[:10] <= '2026-11-14']
    oos_58 = clean[-58:]

    # 1. OUTLIER_SENSITIVITY.csv (Nov 10-14)
    nov_r = [float(t['net_r']) for t in nov10_14]
    nov_sorted_desc = sorted(nov_r, reverse=True)
    total_nov = sum(nov_r)

    outlier_rows = []
    for k, label in [(0, 'ALL_33_TRADES'), (1, 'EX_TOP_1'), (2, 'EX_TOP_2'), (3, 'EX_TOP_3')]:
        if k == 0:
            sub = nov_r
            removed_sum = 0.0
        else:
            removed = nov_sorted_desc[:k]
            removed_sum = sum(removed)
            # Remove k largest values preserving chronological order
            sub = list(nov_r)
            for val in removed:
                sub.remove(val)
        m = calc_metrics(sub)
        outlier_rows.append({
            'scenario': label,
            'removed_count': k,
            'removed_r_sum': round(removed_sum, 4),
            'removed_share_pct': round(100.0 * removed_sum / total_nov, 2) if total_nov else 0.0,
            **m
        })
    with open(f'{OUT_DIR}/OUTLIER_SENSITIVITY.csv', 'w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=list(outlier_rows[0].keys()))
        w.writeheader()
        w.writerows(outlier_rows)

    # 2. CUMULATIVE_R_ANALYSIS.csv (Nov 10-14)
    cum_rows = []
    cum = 0.0
    for i, t in enumerate(nov10_14, 1):
        r = float(t['net_r'])
        cum += r
        cum_rows.append({
            'trade_seq': i,
            'id': t.get('id', ''),
            'opened_at': t.get('opened_at', ''),
            'symbol': t.get('symbol', ''),
            'direction': t.get('direction', ''),
            'strategy': t.get('strategy', ''),
            'net_r': round(r, 4),
            'cumulative_r': round(cum, 4)
        })
    with open(f'{OUT_DIR}/CUMULATIVE_R_ANALYSIS.csv', 'w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=list(cum_rows[0].keys()))
        w.writeheader()
        w.writerows(cum_rows)

    # 3. SETUP_DIRECTION_PERFORMANCE.csv
    setup_rows = []
    for pname, grp in [('FULL_CLEAN_193', clean), ('NOV_10_14_2026', nov10_14), ('OOS_LAST_58', oos_58)]:
        buckets = defaultdict(list)
        for t in grp:
            strat = str(t.get('strategy', 'UNKNOWN')).upper()
            st_type = 'SFP' if 'SFP' in strat else ('ORB' if 'ORB' in strat else strat)
            d = str(t.get('direction', 'UNKNOWN')).upper()
            buckets[f"{d}_{st_type}"].append(float(t['net_r']))
        for cat, vals in sorted(buckets.items()):
            m = calc_metrics(vals)
            setup_rows.append({'period': pname, 'category': cat, **m})
    with open(f'{OUT_DIR}/SETUP_DIRECTION_PERFORMANCE.csv', 'w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=list(setup_rows[0].keys()))
        w.writeheader()
        w.writerows(setup_rows)

    # 4. REGIME_COMPARISON.csv
    reg_rows = [
        {'period': 'NOV_10_14_2026', 'btc_regime': 'HISTORICAL_MIXED', 'trades': len(nov10_14), 'total_r': round(total_nov, 4), 'mean_r': round(total_nov / len(nov10_14), 4)},
        {'period': 'OOS_LAST_58', 'btc_regime': 'HISTORICAL_OOS', 'trades': len(oos_58), 'total_r': round(sum(float(t['net_r']) for t in oos_58), 4), 'mean_r': round(sum(float(t['net_r']) for t in oos_58) / len(oos_58), 4)},
        {'period': 'FORWARD_SHADOW_48', 'btc_regime': 'BTC_4H_ATR_GE_2.40_EXTREME_VOL', 'trades': 11, 'total_r': -5.878, 'mean_r': -0.5344},
    ]
    with open(f'{OUT_DIR}/REGIME_COMPARISON.csv', 'w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=list(reg_rows[0].keys()))
        w.writeheader()
        w.writerows(reg_rows)

    # 5. BOOTSTRAP_RESULTS.csv (Standard vs Block Bootstrap)
    boot_rows = []
    for name, vals in [
        ('NOV_10_14_ALL_33', nov_r),
        ('NOV_10_14_EX_TOP2', outlier_rows[2] and [r for r in nov_r if r not in nov_sorted_desc[:2]]),
        ('OOS_LAST_58', [float(t['net_r']) for t in oos_58]),
        ('FULL_CLEAN_193', [float(t['net_r']) for t in clean]),
    ]:
        ci_std = bootstrap_ci(vals, block_size=1)
        ci_blk = bootstrap_ci(vals, block_size=5)
        boot_rows.append({
            'sample': name,
            'n': len(vals),
            'mean_r': round(sum(vals) / len(vals), 4) if vals else 0.0,
            'std_boot_ci_low': ci_std[0],
            'std_boot_ci_high': ci_std[1],
            'block5_boot_ci_low': ci_blk[0],
            'block5_boot_ci_high': ci_blk[1],
        })
    with open(f'{OUT_DIR}/BOOTSTRAP_RESULTS.csv', 'w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=list(boot_rows[0].keys()))
        w.writeheader()
        w.writerows(boot_rows)

    print("=== OUTLIER SENSITIVITY (NOV 10-14) ===")
    for r in outlier_rows:
        print(r)
    print("=== SETUP DIRECTION PERFORMANCE ===")
    for r in setup_rows:
        print(r)


if __name__ == '__main__':
    main()
