import json
import csv
import os
import math
import random
from datetime import datetime
from collections import defaultdict

OUT_DIR = 'research_master/short_sfp_decay'
os.makedirs(OUT_DIR, exist_ok=True)


def parse_dt(s):
    if not s:
        return None
    try:
        return datetime.fromisoformat(str(s).replace('Z', '+00:00'))
    except Exception:
        return None


def bootstrap_ci(vals, n_boot=2000, seed=42, block_size=1):
    if not vals:
        return 0.0, 0.0
    rng = random.Random(seed)
    n = len(vals)
    means = []
    if block_size <= 1:
        for _ in range(n_boot):
            means.append(sum(vals[rng.randrange(n)] for _ in range(n)) / n)
    else:
        nb = max(1, math.ceil(n / block_size))
        for _ in range(n_boot):
            s = []
            for _ in range(nb):
                st = rng.randrange(n)
                for j in range(block_size):
                    s.append(vals[(st + j) % n])
            s = s[:n]
            means.append(sum(s) / len(s))
    means.sort()
    return round(means[int(0.025 * n_boot)], 4), round(means[int(0.975 * n_boot)], 4)


def metrics(r_list):
    if not r_list:
        return {'count': 0, 'total_r': 0.0, 'mean_r': 0.0, 'win_rate': 0.0, 'pf': 0.0, 'avg_win': 0.0, 'avg_loss': 0.0, 'max_dd': 0.0, 'ci_low': 0.0, 'ci_high': 0.0}
    wins = [r for r in r_list if r > 0]
    losses = [r for r in r_list if r <= 0]
    gw, gl = sum(wins), abs(sum(losses))
    pf = round(gw / gl, 3) if gl > 0 else (999.0 if gw > 0 else 0.0)
    eq, pk, mdd = 0.0, 0.0, 0.0
    for r in r_list:
        eq += r
        pk = max(pk, eq)
        mdd = max(mdd, pk - eq)
    ci_l, ci_h = bootstrap_ci(r_list)
    return {
        'count': len(r_list),
        'total_r': round(sum(r_list), 4),
        'mean_r': round(sum(r_list) / len(r_list), 4),
        'win_rate': round(len(wins) / len(r_list), 4),
        'pf': pf,
        'avg_win': round(sum(wins) / len(wins), 4) if wins else 0.0,
        'avg_loss': round(sum(losses) / len(losses), 4) if losses else 0.0,
        'max_dd': round(mdd, 4),
        'ci_low': ci_l,
        'ci_high': ci_h,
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
    oos_ids = {t.get('id') for t in clean[-58:]}

    short_sfp = [
        t for t in clean
        if str(t.get('direction', '')).upper() == 'SHORT' and 'SFP' in str(t.get('strategy', '')).upper()
    ]
    short_sfp.sort(key=lambda x: str(x.get('closed_at') or x.get('opened_at') or ''))

    for t in short_sfp:
        dt_o = parse_dt(t.get('opened_at'))
        dt_c = parse_dt(t.get('closed_at'))
        t['_dur_min'] = (dt_c - dt_o).total_seconds() / 60.0 if (dt_o and dt_c) else 0.0
        t['_hour'] = dt_o.hour if dt_o else -1
        t['_is_oos'] = t.get('id') in oos_ids

    pre_oos = [t for t in short_sfp if not t['_is_oos']]
    oos = [t for t in short_sfp if t['_is_oos']]
    print(f"SHORT_SFP total={len(short_sfp)}, pre_oos={len(pre_oos)} ({sum(float(x['net_r']) for x in pre_oos):.4f}R), oos={len(oos)} ({sum(float(x['net_r']) for x in oos):.4f}R)")

    # 1. CHRONOLOGICAL_WINDOWS.csv
    win_rows = []
    for wlen, step in [(20, 10), (10, 10), (15, 15), (30, 15)]:
        for start in range(0, max(1, len(short_sfp) - wlen + 1), step):
            chunk = short_sfp[start:start + wlen]
            if len(chunk) < wlen:
                continue
            m = metrics([float(x['net_r']) for x in chunk])
            win_rows.append({
                'window_len': wlen,
                'step': step,
                'start_idx': start + 1,
                'end_idx': start + wlen,
                'start_date': str(chunk[0].get('closed_at', ''))[:10],
                'end_date': str(chunk[-1].get('closed_at', ''))[:10],
                **m
            })
    with open(f'{OUT_DIR}/CHRONOLOGICAL_WINDOWS.csv', 'w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=list(win_rows[0].keys()))
        w.writeheader()
        w.writerows(win_rows)

    # 2. CUMULATIVE_PERFORMANCE.csv
    cum_rows = []
    cum = 0.0
    for i, t in enumerate(short_sfp, 1):
        r = float(t['net_r'])
        cum += r
        cum_rows.append({
            'seq': i,
            'id': t.get('id', ''),
            'closed_at': t.get('closed_at', ''),
            'symbol': t.get('symbol', ''),
            'period': 'OOS' if t['_is_oos'] else 'PRE_OOS',
            'net_r': round(r, 4),
            'cumulative_r': round(cum, 4)
        })
    with open(f'{OUT_DIR}/CUMULATIVE_PERFORMANCE.csv', 'w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=list(cum_rows[0].keys()))
        w.writeheader()
        w.writerows(cum_rows)

    # 3. SYMBOL_ATTRIBUTION.csv & TIME_ATTRIBUTION.csv
    def write_attr(fn, key_fn):
        rows = []
        for pname, grp in [('PRE_OOS_71', pre_oos), ('OOS_43', oos)]:
            b = defaultdict(list)
            for t in grp:
                b[key_fn(t)].append(float(t['net_r']))
            for k, vals in sorted(b.items(), key=lambda x: str(x[0])):
                rows.append({'period': pname, 'group': k, **metrics(vals)})
        with open(f'{OUT_DIR}/{fn}', 'w', newline='', encoding='utf-8') as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
            w.writeheader()
            w.writerows(rows)

    write_attr('SYMBOL_ATTRIBUTION.csv', lambda t: t.get('symbol', 'UNKNOWN'))
    write_attr('TIME_ATTRIBUTION.csv', lambda t: f"{t['_hour']:02d}:00 UTC" if t['_hour'] >= 0 else 'UNKNOWN')

    # 4. EXECUTION_ATTRIBUTION.csv
    exec_rows = []
    for pname, grp in [('PRE_OOS_71', pre_oos), ('OOS_43', oos)]:
        gross = [float(t.get('gross_r', t['net_r'])) for t in grp]
        fees = [float(t.get('fee_r', 0.0) or 0.0) for t in grp]
        nets = [float(t['net_r']) for t in grp]
        durs = sorted([t['_dur_min'] for t in grp])
        exec_rows.append({
            'period': pname,
            'count': len(grp),
            'sum_gross_r': round(sum(gross), 4),
            'sum_fee_r': round(sum(fees), 4),
            'sum_net_r': round(sum(nets), 4),
            'mean_fee_r': round(sum(fees) / len(grp), 4) if grp else 0.0,
            'median_dur_min': round(durs[len(durs) // 2], 1) if durs else 0.0
        })
    with open(f'{OUT_DIR}/EXECUTION_ATTRIBUTION.csv', 'w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=list(exec_rows[0].keys()))
        w.writeheader()
        w.writerows(exec_rows)

    # 5. REGIME_ATTRIBUTION.csv
    reg_rows = [
        {'period': 'PRE_OOS_71', 'regime': 'HISTORICAL_PRE_OOS', **metrics([float(x['net_r']) for x in pre_oos])},
        {'period': 'OOS_43', 'regime': 'HISTORICAL_OOS', **metrics([float(x['net_r']) for x in oos])},
        {'period': 'FORWARD_SHADOW_48', 'regime': 'BTC_4H_ATR_GE_2.40_EXTREME_VOL', **metrics([-1.08, -1.08, 0.42, 0.42, -1.08, -1.08, -1.08, -1.08, 0.42, 0.422, -1.08])},
    ]
    with open(f'{OUT_DIR}/REGIME_ATTRIBUTION.csv', 'w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=list(reg_rows[0].keys()))
        w.writeheader()
        w.writerows(reg_rows)

    # 6. BOOTSTRAP_STABILITY.csv
    boot_rows = []
    for name, grp in [('ALL_114', short_sfp), ('PRE_OOS_71', pre_oos), ('OOS_43', oos)]:
        vals = [float(x['net_r']) for x in grp]
        c1 = bootstrap_ci(vals, block_size=1)
        c5 = bootstrap_ci(vals, block_size=5)
        boot_rows.append({'sample': name, 'n': len(vals), 'mean_r': round(sum(vals) / len(vals), 4), 'std_ci_low': c1[0], 'std_ci_high': c1[1], 'blk5_ci_low': c5[0], 'blk5_ci_high': c5[1]})
    with open(f'{OUT_DIR}/BOOTSTRAP_STABILITY.csv', 'w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=list(boot_rows[0].keys()))
        w.writeheader()
        w.writerows(boot_rows)

    print("=== 20-TRADE ROLLING WINDOWS (STEP 10) ===")
    for r in win_rows:
        if r['window_len'] == 20:
            print(f"{r['start_idx']}-{r['end_idx']} ({r['start_date']}..{r['end_date']}): total={r['total_r']}R, mean={r['mean_r']}R, WR={r['win_rate']}, PF={r['pf']}")


if __name__ == '__main__':
    main()
