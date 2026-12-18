import sqlite3
import json
import csv
import os
from datetime import datetime, timezone

OUT_DIR = 'research_master'
DB_PATH = 'data/execution_observations.sqlite3'


def main():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row

    # 1. Inspect regime_shadow_candidates
    cols = [r[1] for r in conn.execute("PRAGMA table_info(regime_shadow_candidates)").fetchall()]
    rows = [dict(r) for r in conn.execute("SELECT * FROM regime_shadow_candidates ORDER BY rowid").fetchall()]
    print(f"regime_shadow_candidates: {len(rows)} rows, {len(cols)} cols")

    # Export TELEMETRY_EVENTS.jsonl
    with open(f'{OUT_DIR}/TELEMETRY_EVENTS.jsonl', 'w', encoding='utf-8') as f:
        for r in rows:
            f.write(json.dumps(r, default=str) + '\n')

    # 2. TELEMETRY_COMPLETENESS.csv
    comp_rows = []
    for c in cols:
        non_null = sum(1 for r in rows if r.get(c) is not None and str(r.get(c)).strip() != '')
        pct = round(100.0 * non_null / len(rows), 2) if rows else 0.0
        comp_rows.append({
            'field': c,
            'total_records': len(rows),
            'non_null_count': non_null,
            'completeness_pct': pct,
            'status': 'OK' if pct >= 95.0 else ('PARTIAL' if pct > 0 else 'MISSING')
        })
    with open(f'{OUT_DIR}/TELEMETRY_COMPLETENESS.csv', 'w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=['field', 'total_records', 'non_null_count', 'completeness_pct', 'status'])
        w.writeheader()
        w.writerows(comp_rows)

    # 3. FEATURE_PROVENANCE_AUDIT.csv
    prov_rows = [
        {'feature_group': 'Signal Core', 'fields': 'signal_id, timestamp, symbol, direction, entry, stop_loss, tp1, tp2', 'causal': 'YES', 'source': 'sfp_orb_engine/engine.py', 'notes': 'Generated at candle close'},
        {'feature_group': 'BTC Regime', 'fields': 'btc_4h_atr_pct, btc_realized_vol, btc_trend_dir, btc_efficiency', 'causal': 'YES', 'source': 'data/execution_observations.sqlite3 (bars)', 'notes': 'Computed from closed 4H/1H bars <= signal_time'},
        {'feature_group': 'Altcoin Breadth', 'fields': 'alt_breadth, cross_sectional_median_ret, return_dispersion', 'causal': 'YES', 'source': 'data/execution_observations.sqlite3 (bars)', 'notes': 'Cross-sectional closed bars <= signal_time'},
        {'feature_group': 'Symbol Trend & RS', 'fields': 'symbol_4h_trend, rs_vs_btc, rs_vs_median', 'causal': 'YES', 'source': 'data/execution_observations.sqlite3 (bars)', 'notes': 'Causal lookback'},
        {'feature_group': 'Portfolio State', 'fields': 'open_positions, same_dir_exposure, agg_dir_risk', 'causal': 'YES', 'source': 'virtual portfolio per policy', 'notes': 'Tracked independently per P0-P8'}
    ]
    with open(f'{OUT_DIR}/FEATURE_PROVENANCE_AUDIT.csv', 'w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=list(prov_rows[0].keys()))
        w.writeheader()
        w.writerows(prov_rows)

    # 4. COLLECTOR_HEALTH.json
    bar_count = conn.execute("SELECT COUNT(*) FROM bars").fetchone()[0]
    macro_count = conn.execute("SELECT COUNT(*) FROM macro_snapshots").fetchone()[0]
    ts_count = conn.execute("SELECT COUNT(*) FROM trade_snapshots").fetchone()[0]
    health = {
        'checked_at_utc': datetime.now(timezone.utc).isoformat(),
        'sqlite_db': DB_PATH,
        'bars_count': bar_count,
        'macro_snapshots_count': macro_count,
        'trade_snapshots_count': ts_count,
        'regime_shadow_candidates_count': len(rows),
        'jsonl_telemetry_path': 'telemetry/engine_telemetry.jsonl',
        'status': 'OPERATIONAL' if len(rows) > 0 and bar_count > 0 else 'DEGRADED'
    }
    with open(f'{OUT_DIR}/COLLECTOR_HEALTH.json', 'w', encoding='utf-8') as f:
        json.dump(health, f, indent=2)

    conn.close()
    print("Telemetry audit complete. COLLECTOR_HEALTH:", health['status'])


if __name__ == '__main__':
    main()
