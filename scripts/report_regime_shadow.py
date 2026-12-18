"""Read-only count report for Begonya's regime shadow candidate ledger."""
import argparse
import json
import sqlite3
import sys
from collections import Counter
from pathlib import Path
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sfp_orb_engine.config import DATA_DIR


POLICIES = (
    "weekend_baseline",
    "weekend_plus_btc_regime",
    "weekend_btc_plus_breadth_concentration",
)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, default=DATA_DIR / "execution_observations.sqlite3")
    args = parser.parse_args()
    if not args.database.exists():
        raise SystemExit(f"Shadow database not found: {args.database}")

    db_uri = f"file:{quote(args.database.resolve().as_posix(), safe='/:')}?mode=ro"
    with sqlite3.connect(db_uri, uri=True) as db:
        try:
            rows = db.execute(
                "SELECT observed_at, symbol, payload FROM regime_shadow_candidates ORDER BY observed_at"
            ).fetchall()
        except sqlite3.OperationalError as exc:
            raise SystemExit(f"Shadow ledger is not initialized yet: {exc}") from exc

    print(f"records: {len(rows)}")
    print("results: decision counts only; no simulated or realized PnL")
    if rows:
        print(f"first_seen: {rows[0][0]}")
        print(f"last_seen:  {rows[-1][0]}")
    symbols = Counter(row[1] for row in rows)
    if symbols:
        print("symbols:")
        for symbol, count in symbols.most_common():
            print(f"  {symbol}: {count}")

    totals = {policy: Counter() for policy in POLICIES}
    reasons = {policy: Counter() for policy in POLICIES}
    for _, _, raw in rows:
        payload = json.loads(raw)
        for policy in POLICIES:
            decision = payload.get("policies", {}).get(policy, {})
            totals[policy]["allowed" if decision.get("allowed") else "blocked"] += 1
            reasons[policy][str(decision.get("reason", "UNKNOWN"))] += 1

    for policy in POLICIES:
        print(f"{policy}: allowed={totals[policy]['allowed']} blocked={totals[policy]['blocked']}")
        print("  reasons: " + json.dumps(dict(reasons[policy]), ensure_ascii=False, sort_keys=True))


if __name__ == "__main__":
    main()
