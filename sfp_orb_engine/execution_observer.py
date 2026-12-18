"""Passive research archive. Never participates in signal or exit decisions."""
import contextlib
from datetime import datetime, timezone, timedelta
import hashlib
import json
from pathlib import Path
import sqlite3

import pandas as pd

from .config import DATA_DIR
from . import config
from .execution_policy import completed_bars, utc_time


class ExecutionObserver:
    def __init__(self, path=None):
        self.path = Path(path or DATA_DIR / "execution_observations.sqlite3")
        self.follow_until = {}
        self._bar_cache = {}
        self._seen_trade_keys = set()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=NORMAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS bars (
                    symbol TEXT, timeframe TEXT, bar_time TEXT, first_seen_at TEXT,
                    open REAL, high REAL, low REAL, close REAL, volume REAL,
                    fingerprint TEXT, source TEXT,
                    PRIMARY KEY (symbol, timeframe, bar_time, first_seen_at, fingerprint)
                );
                CREATE INDEX IF NOT EXISTS bars_lookup ON bars(symbol, timeframe, bar_time);
                CREATE TABLE IF NOT EXISTS macro_snapshots (
                    fingerprint TEXT, available_at TEXT, source TEXT, payload TEXT,
                    PRIMARY KEY(fingerprint, available_at)
                );
                CREATE TABLE IF NOT EXISTS trade_snapshots (
                    trade_id TEXT, fingerprint TEXT, observed_at TEXT, payload TEXT,
                    PRIMARY KEY(trade_id, fingerprint)
                );
                CREATE TABLE IF NOT EXISTS regime_shadow_candidates (
                    candidate_key TEXT PRIMARY KEY, observed_at TEXT NOT NULL,
                    symbol TEXT NOT NULL, strategy TEXT, direction TEXT,
                    baseline_allowed INTEGER NOT NULL, btc_allowed INTEGER NOT NULL,
                    portfolio_allowed INTEGER NOT NULL, payload TEXT NOT NULL
                );
            """)
            try:
                recent = db.execute(
                    "SELECT symbol, observed_at FROM regime_shadow_candidates ORDER BY observed_at"
                ).fetchall()
                now_utc = datetime.now(timezone.utc)
                for symbol, seen_at in recent:
                    until = utc_time(seen_at) + timedelta(days=7)
                    if until > now_utc:
                        self.follow_until[symbol] = max(until, self.follow_until.get(symbol, until))
            except sqlite3.OperationalError:
                pass
            last = db.execute("SELECT fingerprint FROM macro_snapshots ORDER BY available_at DESC, rowid DESC LIMIT 1").fetchone()
            self.last_macro_hash = last[0] if last else None
        self._cache_version = self._db_version()

    def needs_capture(self, symbol):
        return self.follow_until.get(symbol, datetime.min.replace(tzinfo=timezone.utc)) > datetime.now(timezone.utc)

    @contextlib.contextmanager
    def _connect(self):
        conn = sqlite3.connect(self.path, timeout=5.0)
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _db_version(self):
        wal_path = Path(f"{self.path}-wal")
        main_ns = self.path.stat().st_mtime_ns if self.path.exists() else None
        if wal_path.exists():
            ws = wal_path.stat()
            return (main_ns, ws.st_mtime_ns, ws.st_size)
        return (main_ns, None, 0)

    @staticmethod
    def _now():
        return datetime.now(timezone.utc).isoformat()

    def archive_bars(self, symbol, timeframe, frame, observed_at=None, source=None):
        now = observed_at or self._now()
        minutes = {"1m": 1, "15m": 15, "1h": 60}[timeframe]
        df = completed_bars(frame, minutes, now)
        if df.empty:
            return

        cur_ver = self._db_version()
        if cur_ver != self._cache_version:
            self._bar_cache.clear()
            self._cache_version = cur_ver

        src_label = source or "actual_live_provider_return; upstream feed unspecified"
        rows = []
        for b in df.to_dict(orient="records"):
            values = tuple(float(b[k]) for k in ("open", "high", "low", "close", "volume"))
            if not all(pd.notna(v) and abs(v) != float("inf") for v in values):
                continue
            digest = hashlib.sha256(json.dumps(values).encode()).hexdigest()
            rows.append((symbol, timeframe, b["datetime"].isoformat(), now, *values, digest, src_label))

        if not rows:
            return

        cache_key = (symbol, timeframe)
        sym_cache = self._bar_cache.setdefault(cache_key, {})
        missing_times = [r[2] for r in rows if r[2] not in sym_cache]
        if missing_times:
            with self._connect() as db:
                existing = db.execute(
                    """SELECT bar_time, fingerprint FROM bars
                       WHERE symbol=? AND timeframe=? AND bar_time >= ? AND bar_time <= ?
                       ORDER BY first_seen_at ASC, rowid ASC""",
                    (symbol, timeframe, min(missing_times), max(missing_times)),
                ).fetchall()
            for bt in missing_times:
                sym_cache[bt] = ""
            for bt, fp in existing:
                sym_cache[bt] = fp

        to_insert = [r for r in rows if sym_cache.get(r[2], "") != r[9]]
        if not to_insert:
            return

        with self._connect() as db:
            db.executemany("INSERT OR IGNORE INTO bars VALUES (?,?,?,?,?,?,?,?,?,?,?)", to_insert)
        for r in to_insert:
            sym_cache[r[2]] = r[9]
        if len(sym_cache) > 4000:
            for stale_key in sorted(sym_cache.keys())[:-3000]:
                sym_cache.pop(stale_key, None)
        self._cache_version = self._db_version()

    def archive_macro(self, path, observed_at=None):
        path = Path(path)
        if not path.exists():
            return
        raw = path.read_text(encoding="utf-8")
        payload = json.dumps(json.loads(raw), sort_keys=True, ensure_ascii=False)
        digest = hashlib.sha256(payload.encode()).hexdigest()
        if digest == self.last_macro_hash:
            return
        with self._connect() as db:
            db.execute("INSERT OR IGNORE INTO macro_snapshots VALUES (?,?,?,?)",
                       (digest, observed_at or self._now(), str(path), payload))
        self.last_macro_hash = digest

    def archive_trades(self, trades, observed_at=None):
        now = observed_at or self._now()
        rows = []
        for trade in trades:
            if trade.get("close_reason") in {"STOP_LOSS", "TRAILING_STOP"} and trade.get("closed_at"):
                until = utc_time(trade["closed_at"], legacy_local=True) + timedelta(hours=4)
                if until > datetime.now(timezone.utc):
                    self.follow_until[trade["symbol"]] = max(until, self.follow_until.get(trade["symbol"], until))
            # Ignore polling-only fields to avoid storing identical states each minute.
            payload = json.dumps({k: v for k, v in trade.items() if k != "last_checked_at"},
                                 sort_keys=True, ensure_ascii=False, default=str)
            digest = hashlib.sha256(payload.encode()).hexdigest()
            rows.append((trade["id"], digest, now, payload))
        with self._connect() as db:
            db.executemany("INSERT OR IGNORE INTO trade_snapshots VALUES (?,?,?,?)", rows)

    def archive_regime_shadow_candidate(
        self, candidate, btc_regime, market_breadth=None, active_trades=(), observed_at=None,
        provenance=None,
    ):
        """Record a signal and three shadow-policy decisions; this never routes orders."""
        if not isinstance(candidate, dict) or not candidate.get("symbol"):
            return
        now = observed_at or self._now()
        symbol = str(candidate["symbol"])
        candle = candidate.get("candle_time") or candidate.get("datetime") or candidate.get("timestamp") or now
        key = "|".join(str(x) for x in (
            symbol, candidate.get("strategy", ""), candidate.get("direction", ""), candle
        ))
        reason = str((btc_regime or {}).get("reason", "INSUFFICIENT_DATA"))
        btc_allowed = bool((btc_regime or {}).get("allowed", False)) and reason not in {
            "INSUFFICIENT_DATA", "DISABLED", ""
        }
        direction = str(candidate.get("direction", "")).upper()
        breadth = market_breadth or {"ready": False, "coherent": False, "reason": "INSUFFICIENT_ASSETS"}
        breadth_aligns = bool(breadth.get("coherent")) and breadth.get("direction") == direction
        if not btc_allowed:
            breadth_policy_reason = f"BTC_REGIME_{reason}"
        elif not breadth.get("ready"):
            breadth_policy_reason = "BREADTH_INSUFFICIENT_ASSETS"
        elif not breadth.get("coherent"):
            breadth_policy_reason = "BREADTH_MIXED"
        elif not breadth_aligns:
            breadth_policy_reason = "BREADTH_OPPOSES_SIGNAL"
        else:
            breadth_policy_reason = "ALLOWED"
        payload = {
            "candidate": candidate,
            "candidate_session": "weekend" if utc_time(now).weekday() >= 5 else "weekday",
            "btc_regime": btc_regime or {"reason": "INSUFFICIENT_DATA", "allowed": False},
            "market_breadth": breadth,
            "paper_active_trades_diagnostic": len(active_trades),
            "provenance": provenance or {"source": "engine_live_shadow_capture"},
            "policies": {
                "weekend_baseline": {"allowed": True, "reason": "BASELINE"},
                "weekend_plus_btc_regime": {"allowed": btc_allowed, "reason": reason},
                "weekend_btc_plus_breadth_concentration": {
                    "allowed": btc_allowed and bool(breadth.get("ready")) and breadth_aligns,
                    "reason": breadth_policy_reason,
                    "same_direction_cap": int(getattr(config, "SHADOW_MAX_SAME_DIRECTION", 2)),
                },
            },
            "execution": "SHADOW_ONLY_NO_ORDER",
        }
        with self._connect() as db:
            cursor = db.execute(
                """INSERT OR IGNORE INTO regime_shadow_candidates
                   VALUES (?,?,?,?,?,?,?,?,?)""",
                (key, now, symbol, candidate.get("strategy"), direction,
                 1, int(btc_allowed), int(btc_allowed and bool(breadth.get("ready")) and breadth_aligns),
                 json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)),
            )
        until = utc_time(now) + timedelta(days=7)
        self.follow_until[symbol] = max(until, self.follow_until.get(symbol, until))
        return cursor.rowcount == 1
