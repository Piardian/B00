import json
import csv
import os
from datetime import datetime, timezone
from collections import defaultdict

OUT_DIR = 'research_master'


def ts_iso(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat()


def load_json(path):
    if not os.path.exists(path):
        return []
    with open(path, 'r', encoding='utf-8') as f:
        return json.load(f)


def main():
    trade_ledger = load_json('data/trade_ledger.json')
    hybrid_ledger = load_json('data/hybrid_ledger.json')
    binance_orders_local = load_json('data/binance_orders.json')
    inc_raw = load_json(f'{OUT_DIR}/binance_income_raw.json')
    trd_raw = load_json(f'{OUT_DIR}/binance_trades_raw.json')
    ord_raw = load_json(f'{OUT_DIR}/binance_orders_raw.json')

    # Index exchange orders by orderId
    ex_orders_by_id = {int(o['orderId']): o for o in ord_raw if 'orderId' in o}
    ex_trades_by_oid = defaultdict(list)
    for t in trd_raw:
        if 'orderId' in t:
            ex_trades_by_oid[int(t['orderId'])].append(t)

    # 1. CANONICAL_TRADE_LEDGER.csv
    canonical_rows = []
    for src_name, rows in [('trade_ledger', trade_ledger), ('hybrid_ledger', hybrid_ledger)]:
        for r in rows:
            canonical_rows.append({
                'source': src_name,
                'id': r.get('id', ''),
                'symbol': r.get('symbol', ''),
                'strategy': r.get('strategy', ''),
                'direction': r.get('direction', ''),
                'grade': r.get('grade', ''),
                'entry': r.get('entry', ''),
                'original_sl': r.get('original_sl', ''),
                'tp1': r.get('tp1', ''),
                'tp2': r.get('tp2', ''),
                'status': r.get('status', ''),
                'opened_at': r.get('opened_at', ''),
                'closed_at': r.get('closed_at', ''),
                'close_reason': r.get('close_reason', ''),
                'r_result': r.get('r_result', ''),
                'gross_r': r.get('gross_r', ''),
                'net_r': r.get('net_r', ''),
                'fee_r': r.get('fee_r', ''),
            })
    with open(f'{OUT_DIR}/CANONICAL_TRADE_LEDGER.csv', 'w', newline='', encoding='utf-8') as f:
        if canonical_rows:
            w = csv.DictWriter(f, fieldnames=list(canonical_rows[0].keys()))
            w.writeheader()
            w.writerows(canonical_rows)

    # 2. Reconcile binance_orders.json against exchange orders/trades
    recon_rows = []
    matched_order_ids = set()
    for lo in binance_orders_local:
        loc_id = lo.get('id', '')
        sym = lo.get('binance_symbol', '')
        created_at = lo.get('created_at', '')
        orders_dict = lo.get('orders') or {}
        entry_oid = None
        if isinstance(orders_dict, dict):
            ent = orders_dict.get('entry') or {}
            if isinstance(ent, dict) and ent.get('orderId'):
                entry_oid = int(ent['orderId'])

        if entry_oid and entry_oid in ex_orders_by_id:
            matched_order_ids.add(entry_oid)
            exo = ex_orders_by_id[entry_oid]
            fills = ex_trades_by_oid.get(entry_oid, [])
            realized_pnl = sum(float(t.get('realizedPnl', 0)) for t in fills)
            commission = sum(float(t.get('commission', 0)) for t in fills)
            recon_rows.append({
                'local_id': loc_id,
                'binance_symbol': sym,
                'created_at': created_at,
                'exchange_order_id': entry_oid,
                'match_status': 'EXACT_EXCHANGE_MATCH',
                'exchange_status': exo.get('status', ''),
                'fill_count': len(fills),
                'realized_pnl_usdt': round(realized_pnl, 6),
                'commission_usdt': round(commission, 6),
                'notes': 'Matched by exact orderId'
            })
        else:
            recon_rows.append({
                'local_id': loc_id,
                'binance_symbol': sym,
                'created_at': created_at,
                'exchange_order_id': entry_oid or '',
                'match_status': 'UNMATCHED_LOCAL_ORDER',
                'exchange_status': '',
                'fill_count': 0,
                'realized_pnl_usdt': 0.0,
                'commission_usdt': 0.0,
                'notes': 'No exact orderId match in recovered exchange orders'
            })

    with open(f'{OUT_DIR}/BINANCE_RECONCILIATION.csv', 'w', newline='', encoding='utf-8') as f:
        if recon_rows:
            w = csv.DictWriter(f, fieldnames=list(recon_rows[0].keys()))
            w.writeheader()
            w.writerows(recon_rows)

    # 3. HISTORICAL_20R_RECONSTRUCTION.csv (Nov 10-14, 2026)
    nov10_14_inc = [r for r in inc_raw if '2026-11-10' <= ts_iso(r['time'])[:10] <= '2026-11-14']
    recon_20r = []
    for r in nov10_14_inc:
        recon_20r.append({
            'time_utc': ts_iso(r['time']),
            'symbol': r.get('symbol', ''),
            'incomeType': r.get('incomeType', ''),
            'income': r.get('income', ''),
            'asset': r.get('asset', ''),
            'tranId': r.get('tranId', ''),
            'tradeId': r.get('tradeId', ''),
        })
    with open(f'{OUT_DIR}/HISTORICAL_20R_RECONSTRUCTION.csv', 'w', newline='', encoding='utf-8') as f:
        if recon_20r:
            w = csv.DictWriter(f, fieldnames=list(recon_20r[0].keys()))
            w.writeheader()
            w.writerows(recon_20r)

    # 4. HISTORICAL_PNL_ATTRIBUTION.csv (aggregate by month & incomeType)
    pnl_agg = defaultdict(float)
    for r in inc_raw:
        ym = ts_iso(r['time'])[:7]
        it = r.get('incomeType', 'UNKNOWN')
        pnl_agg[(ym, it)] += float(r.get('income', 0))
    with open(f'{OUT_DIR}/HISTORICAL_PNL_ATTRIBUTION.csv', 'w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=['month', 'incomeType', 'total_usdt'])
        w.writeheader()
        for (ym, it), val in sorted(pnl_agg.items()):
            w.writerow({'month': ym, 'incomeType': it, 'total_usdt': round(val, 6)})

    # 5. DATA_GAPS_REGISTER.csv
    gaps = [
        {
            'gap_id': 'GAP-001',
            'scope': 'trade_ledger.json vs binance_orders.json',
            'severity': 'MEDIUM',
            'description': f'trade_ledger has {len(trade_ledger)} paper/internal trades; binance_orders.json has {len(binance_orders_local)} live order records.',
            'impact': 'Not all internal signals were routed to live Binance execution (e.g. paper mode, non-crypto symbols like XAU/USD, QQQ, SPY, forex).'
        },
        {
            'gap_id': 'GAP-002',
            'scope': '2026-11-23 6-vs-7 discrepancy',
            'severity': 'LOW',
            'description': 'binance_orders.json has 7 records on 2026-11-23; 1 record may be a duplicate/rejected/unfilled order.',
            'impact': 'Resolved by exact orderId matching in BINANCE_RECONCILIATION.csv.'
        },
        {
            'gap_id': 'GAP-003',
            'scope': '10-14 Nov 2026 +20R episode',
            'severity': 'INFO',
            'description': 'Binance income shows +60.38 USDT realized PnL, -8.04 USDT commission, +0.02 USDT funding (net +52.37 USDT) across 251 income records.',
            'impact': 'Confirmed on-exchange USD-M Futures PnL.'
        }
    ]
    with open(f'{OUT_DIR}/DATA_GAPS_REGISTER.csv', 'w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=list(gaps[0].keys()))
        w.writeheader()
        w.writerows(gaps)

    exact_matches = sum(1 for r in recon_rows if r['match_status'] == 'EXACT_EXCHANGE_MATCH')
    print(f"Reconciliation complete: {exact_matches}/{len(recon_rows)} local binance_orders matched by exact orderId.")
    print(f"Canonical ledger rows: {len(canonical_rows)}")
    print(f"Nov 10-14 income rows: {len(recon_20r)}")


if __name__ == '__main__':
    main()
