import csv
import json
import math
import os
import random

IN_COV = 'research_master/short_sfp_matching_failure_investigation/DATA_COVERAGE_REPORT.csv'
IN_MAE = 'research_master/short_sfp_controlled_attribution/ATR_NORMALIZED_EXCURSIONS.csv'
OUT_DIR = 'research_master/short_sfp_final_validation'
os.makedirs(OUT_DIR, exist_ok=True)


def load_csv(path):
    with open(path, 'r', encoding='utf-8') as f:
        return list(csv.DictReader(f))


def mean(v):
    return sum(v) / len(v) if v else 0.0


def std(v):
    if len(v) < 2:
        return 0.0
    m = mean(v)
    return math.sqrt(sum((x - m) ** 2 for x in v) / (len(v) - 1))


def smd(v1, v2):
    if not v1 or not v2:
        return 0.0
    p = math.sqrt(0.5 * (std(v1) ** 2 + std(v2) ** 2))
    return round((mean(v2) - mean(v1)) / p, 4) if p > 0 else 0.0


def main():
    cov = load_csv(IN_COV)
    mae_map = {r['id']: float(r['full_mae_pct']) for r in load_csv(IN_MAE) if r.get('full_mae_pct')}

    pre_all = [r for r in cov if r['period'] == 'PRE_NOV_15']
    post_all = [r for r in cov if r['period'] == 'POST_NOV_15']
    p1 = sum(1 for r in pre_all if r['reason'] != 'OK') / len(pre_all)
    p2 = sum(1 for r in post_all if r['reason'] != 'OK') / len(post_all)
    se = math.sqrt(p1 * (1 - p1) / len(pre_all) + p2 * (1 - p2) / len(post_all))
    diff = p1 - p2

    with open(f'{OUT_DIR}/MISSINGNESS_STATISTICAL_TESTS.csv', 'w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=['pre_n', 'pre_missing_rate', 'post_n', 'post_missing_rate', 'rate_diff', 'ci_low', 'ci_high'])
        w.writeheader()
        w.writerow({'pre_n': len(pre_all), 'pre_missing_rate': round(p1, 4), 'post_n': len(post_all), 'post_missing_rate': round(p2, 4), 'rate_diff': round(diff, 4), 'ci_low': round(diff - 1.96 * se, 4), 'ci_high': round(diff + 1.96 * se, 4)})

    with open(f'{OUT_DIR}/MISSINGNESS_DISTRIBUTION.csv', 'w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=['period', 'reason', 'count'])
        w.writeheader()
        for p, grp in [('PRE_NOV_15', pre_all), ('POST_NOV_15', post_all)]:
            counts = {}
            for r in grp:
                counts[r['reason']] = counts.get(r['reason'], 0) + 1
            for k, v in sorted(counts.items()):
                w.writerow({'period': p, 'reason': k, 'count': v})

    # Eligible records
    elig = [
        {
            'id': r['id'], 'symbol': r['symbol'], 'period': r['period'],
            'atr': float(r['atr_1h_pct']), 'stop': float(r['stop_pct']),
            'net_r': float(r['net_r']), 'mae_pct': mae_map.get(r['id'], 0.0)
        }
        for r in cov if r['reason'] == 'OK'
    ]
    pre = [r for r in elig if r['period'] == 'PRE_NOV_15']
    post = [r for r in elig if r['period'] == 'POST_NOV_15']

    comp_rows = []
    rob_rows = []
    best_pairs = []

    for tol in [0.25, 0.50, 1.00, 2.00]:
        # 1. Greedy without replacement
        used = set()
        g_pairs = []
        for po in post:
            cands = [pr for pr in pre if pr['id'] not in used and pr['symbol'] == po['symbol'] and abs(pr['atr'] - po['atr']) <= tol and abs(pr['stop'] - po['stop']) <= tol]
            if cands:
                b = min(cands, key=lambda pr: abs(pr['atr'] - po['atr']) + abs(pr['stop'] - po['stop']))
                used.add(b['id'])
                g_pairs.append((b, po))

        # 2. With-replacement nearest neighbor
        wr_pairs = []
        for po in post:
            cands = [pr for pr in pre if pr['symbol'] == po['symbol'] and abs(pr['atr'] - po['atr']) <= tol and abs(pr['stop'] - po['stop']) <= tol]
            if cands:
                b = min(cands, key=lambda pr: abs(pr['atr'] - po['atr']) + abs(pr['stop'] - po['stop']))
                wr_pairs.append((b, po))

        if tol == 0.50:
            best_pairs = g_pairs

        for mname, ps in [('GREEDY_1TO1', g_pairs), ('WITH_REPLACEMENT_NN', wr_pairs)]:
            mp1 = [p[0] for p in ps]
            mp2 = [p[1] for p in ps]
            comp_rows.append({
                'method': mname, 'caliper': tol, 'n_pairs': len(ps),
                'atr_smd': smd([x['atr'] for x in mp1], [x['atr'] for x in mp2]),
                'stop_smd': smd([x['stop'] for x in mp1], [x['stop'] for x in mp2]),
                'net_r_diff': round(mean([x['net_r'] for x in mp2]) - mean([x['net_r'] for x in mp1]), 4),
                'mae_pct_diff': round(mean([x['mae_pct'] for x in mp2]) - mean([x['mae_pct'] for x in mp1]), 4),
            })
            rob_rows.append({'method': mname, 'caliper': tol, 'n_pairs': len(ps), 'direction_consistent_mae_up': mean([x['mae_pct'] for x in mp2]) > mean([x['mae_pct'] for x in mp1])})

    with open(f'{OUT_DIR}/MATCHING_METHOD_COMPARISON.csv', 'w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=list(comp_rows[0].keys()))
        w.writeheader()
        w.writerows(comp_rows)

    with open(f'{OUT_DIR}/MATCHING_ROBUSTNESS.csv', 'w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=list(rob_rows[0].keys()))
        w.writeheader()
        w.writerows(rob_rows)

    with open(f'{OUT_DIR}/OPTIMAL_MATCHED_COHORT.csv', 'w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=['symbol', 'pre_id', 'post_id', 'pre_net_r', 'post_net_r', 'pre_mae_pct', 'post_mae_pct'])
        w.writeheader()
        for pr, po in best_pairs:
            w.writerow({'symbol': pr['symbol'], 'pre_id': pr['id'], 'post_id': po['id'], 'pre_net_r': pr['net_r'], 'post_net_r': po['net_r'], 'pre_mae_pct': pr['mae_pct'], 'post_mae_pct': po['mae_pct']})

    print(f"Missingness diff: {diff:.4f} (95% CI [{diff-1.96*se:.4f}, {diff+1.96*se:.4f}])")
    for r in comp_rows:
        print(r)


if __name__ == '__main__':
    main()
