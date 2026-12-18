import csv
import json
import math
import os
import random

IN_DIR = 'research_master/short_sfp_controlled_attribution'
OUT_DIR = 'research_master/short_sfp_final_matched_attribution'
os.makedirs(OUT_DIR, exist_ok=True)


def load_csv(path):
    with open(path, 'r', encoding='utf-8') as f:
        return list(csv.DictReader(f))


def mean(vals):
    return sum(vals) / len(vals) if vals else 0.0


def std(vals):
    if len(vals) < 2:
        return 0.0
    m = mean(vals)
    return math.sqrt(sum((x - m) ** 2 for x in vals) / (len(vals) - 1))


def smd(pre_vals, post_vals):
    if not pre_vals or not post_vals:
        return 0.0
    m1, m2 = mean(pre_vals), mean(post_vals)
    s1, s2 = std(pre_vals), std(post_vals)
    pooled = math.sqrt(0.5 * (s1 ** 2 + s2 ** 2))
    return round((m2 - m1) / pooled, 4) if pooled > 0 else 0.0


def bootstrap_ci(vals, n_boot=2000, seed=42):
    if not vals:
        return 0.0, 0.0
    rng = random.Random(seed)
    n = len(vals)
    means = sorted(sum(vals[rng.randrange(n)] for _ in range(n)) / n for _ in range(n_boot))
    return round(means[int(0.025 * n_boot)], 4), round(means[int(0.975 * n_boot)], 4)


def permutation_p(diffs, n_perm=5000, seed=42):
    if not diffs:
        return 1.0
    obs = abs(mean(diffs))
    rng = random.Random(seed)
    cnt = 0
    for _ in range(n_perm):
        perm = [d if rng.random() < 0.5 else -d for d in diffs]
        if abs(mean(perm)) >= obs:
            cnt += 1
    return round(cnt / n_perm, 4)


def match_cohort(records, atr_tol=0.5, stop_tol=0.5):
    pre = [r for r in records if r['period'] == 'PRE_NOV_15' and r['atr_1h_pct'] is not None]
    post = [r for r in records if r['period'] == 'POST_NOV_15' and r['atr_1h_pct'] is not None]
    used_pre = set()
    pairs = []
    for po in post:
        cands = [
            pr for pr in pre
            if pr['id'] not in used_pre and pr['symbol'] == po['symbol']
            and abs(pr['atr_1h_pct'] - po['atr_1h_pct']) <= atr_tol
            and abs(pr['stop_pct'] - po['stop_pct']) <= stop_tol
        ]
        if cands:
            best = min(cands, key=lambda pr: abs(pr['atr_1h_pct'] - po['atr_1h_pct']) + abs(pr['stop_pct'] - po['stop_pct']))
            used_pre.add(best['id'])
            pairs.append((best, po))
    return pairs


def main():
    atr_rows = {r['id']: r for r in load_csv(f'{IN_DIR}/ATR_NORMALIZED_EXCURSIONS.csv')}
    stop_rows = {r['id']: r for r in load_csv(f'{IN_DIR}/ACTUAL_STOP_RECONSTRUCTION.csv')}

    joined = []
    for tid, sr in stop_rows.items():
        ar = atr_rows.get(tid)
        joined.append({
            'id': tid,
            'symbol': sr['symbol'],
            'period': sr['period'],
            'stop_pct': float(sr['stop_pct']),
            'net_r': float(sr['net_r']),
            'atr_1h_pct': float(ar['atr_1h_pct']) if (ar and ar['atr_1h_pct']) else None,
            'full_mae_pct': float(ar['full_mae_pct']) if (ar and ar['full_mae_pct']) else None,
            'mae_in_atr': float(ar['mae_in_atr']) if (ar and ar['mae_in_atr']) else None,
        })

    # Primary matching: exact symbol + atr_tol=0.5% + stop_tol=0.5%
    pairs = match_cohort(joined, atr_tol=0.5, stop_tol=0.5)
    print(f"Primary matched pairs (exact symbol, ATR<=0.5%, Stop<=0.5%): {len(pairs)}")

    # 1. MATCHED_COHORT.csv
    mc_rows = []
    for i, (pr, po) in enumerate(pairs, 1):
        mc_rows.append({
            'pair_id': i, 'symbol': pr['symbol'],
            'pre_id': pr['id'], 'pre_atr_pct': pr['atr_1h_pct'], 'pre_stop_pct': pr['stop_pct'], 'pre_mae_pct': pr['full_mae_pct'], 'pre_net_r': pr['net_r'],
            'post_id': po['id'], 'post_atr_pct': po['atr_1h_pct'], 'post_stop_pct': po['stop_pct'], 'post_mae_pct': po['full_mae_pct'], 'post_net_r': po['net_r'],
        })
    with open(f'{OUT_DIR}/MATCHED_COHORT.csv', 'w', newline='', encoding='utf-8') as f:
        if mc_rows:
            w = csv.DictWriter(f, fieldnames=list(mc_rows[0].keys()))
            w.writeheader()
            w.writerows(mc_rows)

    # 2. MATCHING_BALANCE_REPORT.csv
    raw_pre = [r for r in joined if r['period'] == 'PRE_NOV_15' and r['atr_1h_pct'] is not None]
    raw_post = [r for r in joined if r['period'] == 'POST_NOV_15' and r['atr_1h_pct'] is not None]
    m_pre = [p[0] for p in pairs]
    m_post = [p[1] for p in pairs]
    bal_rows = [
        {'sample': 'RAW_WITH_ATR', 'covariate': 'atr_1h_pct', 'pre_mean': round(mean([r['atr_1h_pct'] for r in raw_pre]), 4), 'post_mean': round(mean([r['atr_1h_pct'] for r in raw_post]), 4), 'smd': smd([r['atr_1h_pct'] for r in raw_pre], [r['atr_1h_pct'] for r in raw_post])},
        {'sample': 'RAW_WITH_ATR', 'covariate': 'stop_pct', 'pre_mean': round(mean([r['stop_pct'] for r in raw_pre]), 4), 'post_mean': round(mean([r['stop_pct'] for r in raw_post]), 4), 'smd': smd([r['stop_pct'] for r in raw_pre], [r['stop_pct'] for r in raw_post])},
        {'sample': 'MATCHED_COHORT', 'covariate': 'atr_1h_pct', 'pre_mean': round(mean([r['atr_1h_pct'] for r in m_pre]), 4), 'post_mean': round(mean([r['atr_1h_pct'] for r in m_post]), 4), 'smd': smd([r['atr_1h_pct'] for r in m_pre], [r['atr_1h_pct'] for r in m_post])},
        {'sample': 'MATCHED_COHORT', 'covariate': 'stop_pct', 'pre_mean': round(mean([r['stop_pct'] for r in m_pre]), 4), 'post_mean': round(mean([r['stop_pct'] for r in m_post]), 4), 'smd': smd([r['stop_pct'] for r in m_pre], [r['stop_pct'] for r in m_post])},
    ]
    with open(f'{OUT_DIR}/MATCHING_BALANCE_REPORT.csv', 'w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=list(bal_rows[0].keys()))
        w.writeheader()
        w.writerows(bal_rows)

    # 3. MATCHED_PERFORMANCE_COMPARISON.csv
    perf_rows = []
    for label, p1, p2 in [('RAW_WITH_ATR', raw_pre, raw_post), ('MATCHED_COHORT', m_pre, m_post)]:
        for pname, grp in [('PRE_NOV_15', p1), ('POST_NOV_15', p2)]:
            perf_rows.append({
                'sample': label, 'period': pname, 'n': len(grp),
                'mean_net_r': round(mean([r['net_r'] for r in grp]), 4),
                'mean_mae_pct': round(mean([r['full_mae_pct'] for r in grp]), 4),
                'mean_mae_atr': round(mean([r['mae_in_atr'] for r in grp if r['mae_in_atr'] is not None]), 4),
                'mean_stop_pct': round(mean([r['stop_pct'] for r in grp]), 4),
            })
    with open(f'{OUT_DIR}/MATCHED_PERFORMANCE_COMPARISON.csv', 'w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=list(perf_rows[0].keys()))
        w.writeheader()
        w.writerows(perf_rows)

    # 4. STOP_PLACEMENT_ATTRIBUTION.csv
    stop_attr = [
        {'sample': 'RAW_WITH_ATR', 'pre_stop_pct': round(mean([r['stop_pct'] for r in raw_pre]), 4), 'post_stop_pct': round(mean([r['stop_pct'] for r in raw_post]), 4), 'pre_net_r': round(mean([r['net_r'] for r in raw_pre]), 4), 'post_net_r': round(mean([r['net_r'] for r in raw_post]), 4)},
        {'sample': 'MATCHED_COHORT', 'pre_stop_pct': round(mean([r['stop_pct'] for r in m_pre]), 4), 'post_stop_pct': round(mean([r['stop_pct'] for r in m_post]), 4), 'pre_net_r': round(mean([r['net_r'] for r in m_pre]), 4), 'post_net_r': round(mean([r['net_r'] for r in m_post]), 4)},
    ]
    with open(f'{OUT_DIR}/STOP_PLACEMENT_ATTRIBUTION.csv', 'w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=list(stop_attr[0].keys()))
        w.writeheader()
        w.writerows(stop_attr)

    # 5. STATISTICAL_RESULTS.csv
    mae_diffs = [po['full_mae_pct'] - pr['full_mae_pct'] for pr, po in pairs]
    r_diffs = [po['net_r'] - pr['net_r'] for pr, po in pairs]
    stat_rows = [
        {'metric': 'matched_mae_pct_diff', 'n_pairs': len(pairs), 'mean_diff': round(mean(mae_diffs), 4), 'ci_low': bootstrap_ci(mae_diffs)[0], 'ci_high': bootstrap_ci(mae_diffs)[1], 'perm_p': permutation_p(mae_diffs)},
        {'metric': 'matched_net_r_diff', 'n_pairs': len(pairs), 'mean_diff': round(mean(r_diffs), 4), 'ci_low': bootstrap_ci(r_diffs)[0], 'ci_high': bootstrap_ci(r_diffs)[1], 'perm_p': permutation_p(r_diffs)},
    ]
    with open(f'{OUT_DIR}/STATISTICAL_RESULTS.csv', 'w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=list(stat_rows[0].keys()))
        w.writeheader()
        w.writerows(stat_rows)

    # 6. ROBUSTNESS_TESTS.csv
    rob_rows = []
    for atol, stol in [(0.25, 0.25), (0.5, 0.5), (1.0, 1.0)]:
        ps = match_cohort(joined, atr_tol=atol, stop_tol=stol)
        md = [po['full_mae_pct'] - pr['full_mae_pct'] for pr, po in ps]
        rd = [po['net_r'] - pr['net_r'] for pr, po in ps]
        rob_rows.append({'atr_tol': atol, 'stop_tol': stol, 'n_pairs': len(ps), 'mean_mae_pct_diff': round(mean(md), 4), 'mean_net_r_diff': round(mean(rd), 4)})
    with open(f'{OUT_DIR}/ROBUSTNESS_TESTS.csv', 'w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=list(rob_rows[0].keys()))
        w.writeheader()
        w.writerows(rob_rows)

    # 7. ENTRY_QUALITY_COMPARISON.csv
    eq_rows = [
        {'feature': 'mae_pct_matched', 'pre_mean': round(mean([r['full_mae_pct'] for r in m_pre]), 4), 'post_mean': round(mean([r['full_mae_pct'] for r in m_post]), 4), 'n': len(pairs)},
        {'feature': 'net_r_matched', 'pre_mean': round(mean([r['net_r'] for r in m_pre]), 4), 'post_mean': round(mean([r['net_r'] for r in m_post]), 4), 'n': len(pairs)},
    ]
    with open(f'{OUT_DIR}/ENTRY_QUALITY_COMPARISON.csv', 'w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=list(eq_rows[0].keys()))
        w.writeheader()
        w.writerows(eq_rows)

    print("=== BALANCE REPORT ===")
    for r in bal_rows:
        print(r)
    print("=== MATCHED PERFORMANCE ===")
    for r in perf_rows:
        print(r)
    print("=== STATISTICAL RESULTS ===")
    for r in stat_rows:
        print(r)


if __name__ == '__main__':
    main()
