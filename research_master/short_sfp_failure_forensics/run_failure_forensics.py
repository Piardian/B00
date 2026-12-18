import json
import csv
import os
import sqlite3
from datetime import datetime
from collections import defaultdict

OUT_DIR = 'research_master/short_sfp_failure_forensics'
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

    lifecycle_rows = []
    mfe_rows = []

    for t in short_sfp:
        tid = t.get('id', '')
        sym = t.get('symbol', '')
        opened = str(t.get('opened_at', ''))
        closed = str(t.get('closed_at', ''))
        period = 'POST_NOV_15' if opened[:10] >= '2026-11-15' else 'PRE_NOV_15'

        entry = float(t.get('entry', 0) or 0)
        sl = float(t.get('original_sl', 0) or 0)
        tp1 = float(t.get('tp1', 0) or 0)
        tp2 = float(t.get('tp2', 0) or 0)
        risk = abs(sl - entry)
        net_r = float(t.get('net_r', 0) or 0)
        gross_r = float(t.get('gross_r', net_r) or net_r)
        fee_r = float(t.get('fee_r', 0) or 0)

        dt_o = parse_dt(opened)
        dt_c = parse_dt(closed)
        dur_min = (dt_c - dt_o).total_seconds() / 60.0 if (dt_o and dt_c) else 0.0

        # Query bars for symbol between opened and closed
        bars = conn.execute(
            "SELECT bar_time, high, low FROM bars WHERE symbol = ? AND bar_time >= ? AND bar_time <= ? ORDER BY bar_time ASC",
            (sym, opened[:19], closed[:19])
        ).fetchall()

        if bars and risk > 0:
            min_low = min(float(b['low']) for b in bars)
            max_high = max(float(b['high']) for b in bars)
            mfe_abs = max(0.0, entry - min_low)
            mae_abs = max(0.0, max_high - entry)
            mfe_r = round(mfe_abs / risk, 4)
            mae_r = round(mae_abs / risk, 4)
            reached_tp1 = any(float(b['low']) <= tp1 for b in bars) if tp1 > 0 else False
            reached_tp2 = any(float(b['low']) <= tp2 for b in bars) if tp2 > 0 else False
            reached_sl = any(float(b['high']) >= sl for b in bars) if sl > 0 else False
            ambiguous = any((float(b['high']) >= sl and float(b['low']) <= tp1) for b in bars) if (sl > 0 and tp1 > 0) else False
            has_bars = True
        else:
            mfe_abs, mae_abs, mfe_r, mae_r = None, None, None, None
            reached_tp1, reached_tp2, reached_sl, ambiguous = None, None, None, None
            has_bars = False

        lifecycle_rows.append({
            'id': tid, 'symbol': sym, 'period': period, 'opened_at': opened, 'closed_at': closed,
            'dur_min': round(dur_min, 1), 'entry': entry, 'original_sl': sl, 'tp1': tp1, 'tp2': tp2,
            'risk_pct': round(100.0 * risk / entry, 3) if entry > 0 else 0.0,
            'gross_r': round(gross_r, 4), 'fee_r': round(fee_r, 4), 'net_r': round(net_r, 4),
            'close_reason': t.get('close_reason', ''), 'has_bars': has_bars, 'bar_count': len(bars)
        })

        mfe_rows.append({
            'id': tid, 'symbol': sym, 'period': period, 'has_bars': has_bars,
            'mfe_r': mfe_r, 'mae_r': mae_r, 'net_r': round(net_r, 4),
            'reached_tp1': reached_tp1, 'reached_tp2': reached_tp2, 'reached_sl': reached_sl,
            'candle_ambiguous': ambiguous
        })

    conn.close()

    with open(f'{OUT_DIR}/TRADE_LIFECYCLE_RECONSTRUCTION.csv', 'w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=list(lifecycle_rows[0].keys()))
        w.writeheader()
        w.writerows(lifecycle_rows)

    with open(f'{OUT_DIR}/MFE_MAE_ANALYSIS.csv', 'w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=list(mfe_rows[0].keys()))
        w.writeheader()
        w.writerows(mfe_rows)

    # Summarize PRE vs POST
    for p in ['PRE_NOV_15', 'POST_NOV_15']:
        sub_l = [r for r in lifecycle_rows if r['period'] == p]
        sub_m = [r for r in mfe_rows if r['period'] == p and r['has_bars']]
        avg_net = sum(r['net_r'] for r in sub_l) / len(sub_l)
        avg_fee = sum(r['fee_r'] for r in sub_l) / len(sub_l)
        avg_risk_pct = sum(r['risk_pct'] for r in sub_l) / len(sub_l)
        avg_dur = sum(r['dur_min'] for r in sub_l) / len(sub_l)
        print(f"{p}: n={len(sub_l)}, with_bars={len(sub_m)}, avg_net_r={avg_net:.4f}, avg_fee_r={avg_fee:.4f}, avg_risk_pct={avg_risk_pct:.3f}%, avg_dur_min={avg_dur:.1f}")
        if sub_m:
            avg_mfe = sum(r['mfe_r'] for r in sub_m) / len(sub_m)
            avg_mae = sum(r['mae_r'] for r in sub_m) / len(sub_m)
            tp1_pct = 100.0 * sum(1 for r in sub_m if r['reached_tp1']) / len(sub_m)
            sl_pct = 100.0 * sum(1 for r in sub_m if r['reached_sl']) / len(sub_m)
            print(f"  MFE/MAE (with_bars={len(sub_m)}): avg_MFE={avg_mfe:.3f}R, avg_MAE={avg_mae:.3f}R, reached_TP1={tp1_pct:.1f}%, reached_SL={sl_pct:.1f}%")


if __name__ == '__main__':
    main()
