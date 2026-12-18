"""Recover exact shadow-only candidates missing from the initial telemetry capture.

Only telemetry events containing the full candidate payload are imported. Prices
and regime values are taken from that event; no new trades or orders are made.
"""
import json
from pathlib import Path
import sqlite3
import sys
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sfp_orb_engine.config import TELEMETRY_DIR
from sfp_orb_engine.execution_observer import ExecutionObserver


def main():
    telemetry = TELEMETRY_DIR / "engine_telemetry.jsonl"
    # The file is very large; only recent records are relevant to the weekend.
    with telemetry.open("rb") as stream:
        stream.seek(0, 2)
        size = stream.tell()
        stream.seek(max(0, size - 64 * 1024 * 1024))
        chunk = stream.read().decode("utf-8", errors="replace")

    observer = ExecutionObserver()
    imported = 0
    seen_keys = set()
    for line in chunk.splitlines():
        try:
            event = json.loads(line)
        except (json.JSONDecodeError, TypeError):
            continue
        if event.get("event") != "SHADOW_CANDIDATE_ONLY":
            continue
        data = event.get("data") or {}
        candidate = data.get("candidate")
        observed_at = event.get("timestamp")
        if not isinstance(candidate, dict) or not candidate.get("symbol") or not observed_at:
            continue
        key = "|".join(str(value) for value in (
            candidate.get("symbol"), candidate.get("strategy", ""),
            candidate.get("direction", ""), candidate.get("datetime", ""),
        ))
        if key in seen_keys:
            continue
        seen_keys.add(key)
        observed_dt = datetime.fromisoformat(observed_at)
        if observed_dt.tzinfo is None:
            observed_dt = observed_dt.replace(tzinfo=ZoneInfo("Europe/Istanbul"))
        observed_utc = observed_dt.astimezone(timezone.utc).isoformat()
        regime = {
            "allowed": False,
            "reason": data.get("reason", "REGIME_BLOCKED"),
            "recovered_from_telemetry": True,
        }
        # The initial process did not persist breadth with these events. Keep
        # that unknown explicit; policy C already fails the common BTC gate.
        stored = observer.archive_regime_shadow_candidate(
            candidate,
            regime,
            market_breadth={
                "ready": False, "coherent": False,
                "reason": "BREADTH_SNAPSHOT_NOT_IN_ORIGINAL_TELEMETRY",
            },
            observed_at=observed_utc,
            provenance={
                "source": "recovered_from_original_telemetry",
                "event": "SHADOW_CANDIDATE_ONLY",
                "original_telemetry_timestamp": observed_at,
                "observed_at_utc": observed_utc,
                "regime_reason": data.get("reason"),
                "note": "Exact candidate payload recovered; breadth was not recorded in the original event.",
            },
        )
        imported += int(bool(stored))
        # First import wrote a naive local time; normalize an existing recovered
        # row so the evaluator uses the correct forward 1m bars.
        candidate_key = "|".join(str(value) for value in (
            candidate.get("symbol"), candidate.get("strategy", ""),
            candidate.get("direction", ""), candidate.get("candle_time")
            or candidate.get("datetime") or candidate.get("timestamp") or observed_utc,
        ))
        with sqlite3.connect(observer.path, timeout=5) as db:
            row = db.execute(
                "SELECT payload FROM regime_shadow_candidates WHERE candidate_key=?", (candidate_key,)
            ).fetchone()
            if row:
                payload = json.loads(row[0])
                if (payload.get("provenance") or {}).get("source") == "recovered_from_original_telemetry":
                    db.execute(
                        "UPDATE regime_shadow_candidates SET observed_at=?,payload=? WHERE candidate_key=?",
                        (observed_utc, json.dumps(payload, ensure_ascii=False, sort_keys=True), candidate_key),
                    )
    print(f"telemetry_candidates_found: {len(seen_keys)}")
    print(f"new_records_imported: {imported}")


if __name__ == "__main__":
    main()
