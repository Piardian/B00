"""Read-only conservative evaluation of regime-shadow candidates from archived 1m bars."""
import argparse
import json
import sqlite3
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sfp_orb_engine import config
from sfp_orb_engine.config import DATA_DIR, EVIDENCE_DIR

POLICIES = (
    "weekend_baseline",
    "weekend_plus_btc_regime",
    "weekend_btc_plus_breadth_concentration",
)
POLICY_LABELS = {
    "weekend_baseline": "Temel yaklaşım",
    "weekend_plus_btc_regime": "Temel + BTC rejim filtresi",
    "weekend_btc_plus_breadth_concentration": "BTC rejimi + piyasa genişliği",
}
FEE_R = 0.08
SPREAD_RATIO = 0.0004
EXPIRY = timedelta(minutes=15 * config.LIMIT_EXPIRY_BARS)


def dt(value):
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed.astimezone(timezone.utc)


def decide(candidate, bars, observed_at):
    """Mirror passive-limit fill and conservative OHLC ordering; return no invented result on gaps."""
    direction = str(candidate.get("direction", "")).upper()
    long = direction == "LONG"
    try:
        entry, sl = float(candidate["entry"]), float(candidate["stop_loss"])
        tp1, tp2 = float(candidate["tp1"]), float(candidate["tp2"])
    except (KeyError, TypeError, ValueError):
        return "INVALID_SIGNAL", None
    risk = abs(entry - sl)
    if direction not in {"LONG", "SHORT"} or risk <= 0:
        return "INVALID_SIGNAL", None
    tp1_r, tp2_r = abs(tp1 - entry) / risk, abs(tp2 - entry) / risk
    spread = entry * SPREAD_RATIO
    is_limit = bool(candidate.get("is_limit", False))
    # Skip the in-progress minute containing the signal timestamp. Only fully
    # post-signal one-minute candles can provide a causal fill or exit.
    first_full_bar = observed_at.replace(second=0, microsecond=0) + timedelta(minutes=1)
    eligible = [b for b in bars if dt(b[0]) >= first_full_bar]
    if eligible and dt(eligible[0][0]) != first_full_bar:
        return "DATA_GAP", None
    fill_index = 0 if (not is_limit and eligible) else None
    previous_at = None
    if is_limit:
        for i, bar in enumerate(eligible):
            at, high, low = dt(bar[0]), float(bar[1]), float(bar[2])
            if previous_at is not None and at - previous_at != timedelta(minutes=1):
                return "DATA_GAP", None
            previous_at = at
            if at + timedelta(minutes=1) >= observed_at + EXPIRY:
                return "NO_FILL", None
            touched = low <= entry - spread if long else high >= entry + spread
            if touched:
                fill_index = i
                if (low <= sl if long else high >= sl):
                    return "CLOSED", -1.0 - FEE_R
                break
            if (high >= tp1 + spread if long else low <= tp1 - spread):
                return "NO_FILL", None
    elif fill_index is not None:
        # CLOSE entries are filled at the recorded signal price; mirror the
        # tracker by checking the first full bar for a stop, not targets.
        first = eligible[0]
        if (float(first[2]) <= sl if long else float(first[1]) >= sl):
            return "CLOSED", -1.0 - FEE_R
    if fill_index is None:
        if eligible and dt(eligible[-1][0]) + timedelta(minutes=1) >= observed_at + EXPIRY:
            return "NO_FILL", None
        return "PENDING_OR_INSUFFICIENT_FUTURE", None

    tp1_done = False
    current_stop = sl
    previous_at = dt(eligible[fill_index][0])
    for bar in eligible[fill_index + 1:]:
        at = dt(bar[0])
        if at - previous_at != timedelta(minutes=1):
            return "DATA_GAP", None
        previous_at = at
        high, low = float(bar[1]), float(bar[2])
        stop = low <= current_stop if long else high >= current_stop
        t1 = high >= tp1 + spread if long else low <= tp1 - spread
        t2 = high >= tp2 + spread if long else low <= tp2 - spread
        if stop:
            stop_r = ((current_stop - entry) if long else (entry - current_stop)) / risk
            return "CLOSED", (0.5 * tp1_r + 0.5 * stop_r - FEE_R) if tp1_done else (-1.0 - FEE_R)
        if not tp1_done and t1:
            tp1_done = True
            current_stop = entry
        if tp1_done and t2:
            # TP2 leaves a 20% runner. Do not invent its trailing-stop exit.
            return "RUNNER_UNRESOLVED", 0.5 * tp1_r + 0.3 * tp2_r - FEE_R
    return "OPEN_OR_INSUFFICIENT_FUTURE", None


def terminal_release(candidate, bars, observed_at, final_outcome):
    """Find the first fully observed terminal bar; unresolved/gapped trades keep capacity."""
    if final_outcome == "NO_FILL":
        return observed_at + EXPIRY
    if final_outcome not in {"CLOSED", "RUNNER_UNRESOLVED"}:
        return None
    first = observed_at.replace(second=0, microsecond=0) + timedelta(minutes=1)
    eligible = [bar for bar in bars if dt(bar[0]) >= first]
    # Terminal outcomes persist as more post-signal bars are appended, so a
    # binary search avoids repeatedly replaying a long one-minute archive.
    low, high = 1, len(eligible)
    while low < high:
        middle = (low + high) // 2
        outcome, _ = decide(candidate, eligible[:middle], observed_at)
        if outcome in {"CLOSED", "RUNNER_UNRESOLVED", "NO_FILL"}:
            high = middle
        else:
            low = middle + 1
    if eligible and low <= len(eligible):
        outcome, _ = decide(candidate, eligible[:low], observed_at)
        if outcome in {"CLOSED", "RUNNER_UNRESOLVED", "NO_FILL"}:
            return dt(eligible[low - 1][0]) + timedelta(minutes=1)
    return None


def risk_release_time(candidate, bars, observed_at, final_outcome):
    """First bar at which the engine's PENDING_LIMIT/OPEN risk quota is freed."""
    if final_outcome == "DATA_GAP":
        return None
    if final_outcome == "NO_FILL":
        return observed_at + EXPIRY
    if final_outcome == "INVALID_SIGNAL":
        return observed_at
    try:
        direction = str(candidate["direction"]).upper()
        entry, sl, tp1 = (float(candidate[k]) for k in ("entry", "stop_loss", "tp1"))
    except (KeyError, TypeError, ValueError):
        return None
    if direction not in {"LONG", "SHORT"}:
        return None
    long = direction == "LONG"
    spread = entry * SPREAD_RATIO
    first_full_bar = observed_at.replace(second=0, microsecond=0) + timedelta(minutes=1)
    eligible = [bar for bar in bars if dt(bar[0]) >= first_full_bar]
    if not eligible or dt(eligible[0][0]) != first_full_bar:
        return None

    fill_index = None
    if bool(candidate.get("is_limit", False)):
        previous_at = None
        for index, bar in enumerate(eligible):
            at, high, low = dt(bar[0]), float(bar[1]), float(bar[2])
            if previous_at is not None and at - previous_at != timedelta(minutes=1):
                return None
            previous_at = at
            if at + timedelta(minutes=1) >= observed_at + EXPIRY:
                return observed_at + EXPIRY
            touched = low <= entry - spread if long else high >= entry + spread
            if touched:
                fill_index = index
                if (low <= sl if long else high >= sl):
                    return at + timedelta(minutes=1)
                break
            if (high >= tp1 + spread if long else low <= tp1 - spread):
                return observed_at + EXPIRY
    elif eligible:
        fill_index = 0
        first = eligible[0]
        if (float(first[2]) <= sl if long else float(first[1]) >= sl):
            return dt(first[0]) + timedelta(minutes=1)
    if fill_index is None:
        return None

    previous_at = dt(eligible[fill_index][0])
    for bar in eligible[fill_index + 1:]:
        at, high, low = dt(bar[0]), float(bar[1]), float(bar[2])
        if at - previous_at != timedelta(minutes=1):
            return None
        previous_at = at
        stopped = low <= sl if long else high >= sl
        reached_tp1 = high >= tp1 + spread if long else low <= tp1 - spread
        if stopped or reached_tp1:
            return at + timedelta(minutes=1)
    return None


def open_mark_r(candidate, bars, observed_at):
    """Unrealized close-to-market R for still-open entries, kept outside realized PnL."""
    try:
        direction = str(candidate["direction"]).upper()
        entry, sl = float(candidate["entry"]), float(candidate["stop_loss"])
        risk = abs(entry - sl)
    except (KeyError, TypeError, ValueError):
        return None
    if direction not in {"LONG", "SHORT"} or risk <= 0:
        return None
    first_full_bar = observed_at.replace(second=0, microsecond=0) + timedelta(minutes=1)
    eligible = [bar for bar in bars if dt(bar[0]) >= first_full_bar]
    if not eligible:
        return None
    if bool(candidate.get("is_limit", False)):
        spread = entry * SPREAD_RATIO
        long = direction == "LONG"
        if not any(
            (float(bar[2]) <= entry - spread if long else float(bar[1]) >= entry + spread)
            for bar in eligible
        ):
            return None
    last_close = float(eligible[-1][3])
    move = (last_close - entry) if direction == "LONG" else (entry - last_close)
    return move / risk - FEE_R


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--database", type=Path, default=DATA_DIR / "execution_observations.sqlite3")
    ap.add_argument("--output", type=Path, default=EVIDENCE_DIR / "regime_shadow_forward_latest.md")
    args = ap.parse_args()
    if not args.database.exists():
        raise SystemExit(f"Database not found: {args.database}")
    uri = f"file:{quote(args.database.resolve().as_posix(), safe='/:')}?mode=ro"
    with sqlite3.connect(uri, uri=True) as db:
        try:
            candidates = db.execute(
                "SELECT observed_at,symbol,payload FROM regime_shadow_candidates ORDER BY observed_at"
            ).fetchall()
        except sqlite3.OperationalError as exc:
            raise SystemExit(f"Shadow ledger is not initialized: {exc}") from exc
        all_symbols = sorted({r[1] for r in candidates})
        bars_by_symbol = {}
        for symbol in all_symbols:
            symbol_first = min(
                observed_at for observed_at, candidate_symbol, _ in candidates
                if candidate_symbol == symbol
            )
            first_full_bar = dt(symbol_first).replace(second=0, microsecond=0) + timedelta(minutes=1)
            bars_by_symbol[symbol] = db.execute(
                """SELECT bar_time,high,low,close,open FROM (
                       SELECT bar_time,high,low,close,open,
                              ROW_NUMBER() OVER (
                                  PARTITION BY bar_time ORDER BY first_seen_at ASC, rowid ASC
                              ) AS version_rank
                       FROM bars WHERE symbol=? AND timeframe='1m' AND bar_time>=?
                   ) WHERE version_rank=1 ORDER BY bar_time""",
                (symbol, first_full_bar.isoformat()),
            ).fetchall()

    summary = {p: defaultdict(float) for p in POLICIES}
    state_counts = {p: defaultdict(int) for p in POLICIES}
    gate_counts = {p: Counter() for p in POLICIES}
    gate_reasons = {p: Counter() for p in POLICIES}
    books = {p: [] for p in POLICIES}
    recovered_records = 0
    candidate_results = []
    session_counts = Counter()
    direction_counts = Counter()
    observed_atrs = []
    breadth_reasons = Counter()
    for observed, symbol, raw in candidates:
        payload = json.loads(raw)
        recovered_records += str((payload.get("provenance") or {}).get("source", "")).startswith("recovered_from_")
        candidate = payload.get("candidate", {})
        seen_at = dt(observed)
        session_counts["weekend" if seen_at.weekday() >= 5 else "weekday"] += 1
        direction_counts[str(candidate.get("direction", "UNKNOWN")).upper()] += 1
        regime_atr = (payload.get("btc_regime") or {}).get("atr_pct")
        if isinstance(regime_atr, (int, float)):
            observed_atrs.append(float(regime_atr))
        breadth_reasons[str((payload.get("market_breadth") or {}).get("reason", "SNAPSHOT_MISSING"))] += 1
        bars = bars_by_symbol.get(symbol, [])
        outcome, net_r = decide(candidate, bars, seen_at)
        mark_r = open_mark_r(candidate, bars, seen_at)
        release = terminal_release(candidate, bars, seen_at, outcome)
        candidate_results.append({
            "observed": observed,
            "symbol": symbol,
            "direction": candidate.get("direction", "?"),
            "outcome": outcome,
            "net_r": net_r,
            "mark_r": mark_r,
            "policies": payload.get("policies", {}),
            "book_status": {},
            "source": (payload.get("provenance") or {}).get("source", "engine_live_shadow_capture"),
        })
        for policy in POLICIES:
            decision = payload.get("policies", {}).get(policy, {})
            gate_counts[policy]["allowed" if decision.get("allowed") else "blocked"] += 1
            gate_reasons[policy][str(decision.get("reason", "UNKNOWN"))] += 1
            if not decision.get("allowed"):
                candidate_results[-1]["book_status"][policy] = f"GATE_BLOCKED:{decision.get('reason', 'UNKNOWN')}"
                continue
            state_counts[policy]["candidate"] += 1
            books[policy] = [t for t in books[policy] if t["release"] is None or t["release"] > seen_at]
            book = books[policy]
            for trade in book:
                if trade["risk_release"] is not None and trade["risk_release"] <= seen_at:
                    trade["risk_bearing"] = False
            direction = str(candidate.get("direction", "")).upper()
            if policy == POLICIES[2]:
                same_direction = sum(t["direction"] == direction for t in book)
            else:
                same_direction = sum(t["direction"] == direction and t["risk_bearing"] for t in book)
            cap_direction = int(config.SHADOW_MAX_SAME_DIRECTION) if policy == POLICIES[2] else int(getattr(config, "MAX_CRYPTO_SAME_DIRECTION", 2))
            risk = float(candidate.get("risk_multiplier", 1.0) or 1.0)
            if (any(t["symbol"] == symbol for t in book)
                    or len(book) >= int(config.MAX_TOTAL_CRYPTO_TRADES)
                    or sum(t["risk_bearing"] for t in book) >= int(config.MAX_ACTIVE_CRYPTO_TRADES)
                    or same_direction >= cap_direction
                    or sum(t["risk"] for t in book) + risk > float(config.MAX_OPEN_RISK_R)):
                state_counts[policy]["CAPACITY_BLOCKED"] += 1
                candidate_results[-1]["book_status"][policy] = "CAPACITY_BLOCKED"
                continue
            books[policy].append({"symbol": symbol, "direction": direction,
                                  "risk": risk, "risk_bearing": True,
                                  "risk_release": risk_release_time(candidate, bars, seen_at, outcome),
                                  "release": release})
            state_counts[policy][outcome] += 1
            candidate_results[-1]["book_status"][policy] = outcome
            if outcome in {"OPEN_OR_INSUFFICIENT_FUTURE", "PENDING_OR_INSUFFICIENT_FUTURE"}:
                marked = open_mark_r(candidate, bars, seen_at)
                if marked is not None:
                    summary[policy]["open_mtm_net_r"] += marked
                    summary[policy]["open_mtm_count"] += 1
            if outcome == "CLOSED" and net_r is not None:
                summary[policy]["closed_net_r"] += net_r
                summary[policy]["closed"] += 1
                summary[policy]["closed_wins" if net_r > 0 else "closed_losses"] += 1
            elif outcome == "RUNNER_UNRESOLVED" and net_r is not None:
                summary[policy]["realized_partial_r"] += net_r

    lines = [
        "# Begonya00: İleriye Dönük Rejim Gölge Değerlendirmesi",
        "",
        f"- Aday sayısı: {len(candidates)}",
        f"- Telemetri logundan kurtarılan, tam aday yükü içeren kayıt: {recovered_records}",
        f"- Adayların zaman dağılımı: hafta sonu {session_counts['weekend']}, hafta içi {session_counts['weekday']}",
        f"- Yön dağılımı: {json.dumps(dict(direction_counts), ensure_ascii=False, sort_keys=True)}",
        (f"- BTC 4H ATR% (kaydı olan {len(observed_atrs)} aday): min {min(observed_atrs):.2f}, "
         f"ortalama {sum(observed_atrs)/len(observed_atrs):.2f}, max {max(observed_atrs):.2f}; "
         f"rejim engeli eşiği %{config.REGIME_EXTREME_ATR_PCT:.2f}." if observed_atrs else "- BTC ATR kaydı yok."),
        f"- Piyasa genişliği kayıtları: {json.dumps(dict(breadth_reasons), ensure_ascii=False, sort_keys=True)}",
        f"- Veri aralığı: {candidates[0][0] if candidates else 'henüz yok'} - {candidates[-1][0] if candidates else 'henüz yok'}",
        "- Fiyat kaynağı: ilk gözlenen 1 dakikalık OHLC sürümü; belirsiz mumlarda stop önce sayılır.",
        f"- Limit emir süresi: {15 * config.LIMIT_EXPIRY_BARS} dakika (motor ayarı).",
        f"- Maliyet varsayımı: tamamlanan işlem başına {FEE_R:.2f}R; Binance gerçekleşmiş komisyonu/dolumu değildir.",
        "- Market girişleri sinyaldeki kayıtlı fiyatla kabul edilir; gece boşluğu ve kayma modellenmez.",
        "- Her politika ayrı sanal portföyde değerlendirilir; kapasite motorun kripto kotalarına göre simüle edilir.",
        "- Sonuçlanmamış veya veri boşluğu olan işlemler slotu ihtiyatlı biçimde tutar; hiçbir emir gönderilmez.",
        "",
    ]
    if not candidates:
        lines.extend([
            "**Henüz performans sonucu yok.** Gölge aday kaydı oluşmadan politika karşılaştırması yapılamaz.",
            "",
        ])
    for policy in POLICIES:
        counts, pnl = state_counts[policy], summary[policy]
        lines.extend([
            f"## {POLICY_LABELS[policy]}",
            "",
            f"- Rejim kapısı: izinli {gate_counts[policy]['allowed']}; engelli {gate_counts[policy]['blocked']}",
            f"- Kapı gerekçeleri: {json.dumps(dict(gate_reasons[policy]), ensure_ascii=False, sort_keys=True)}",
            f"- Sanal deftere uygun aday: {int(counts['candidate'])}",
            f"- Kapanan: {int(counts['CLOSED'])} ({int(pnl['closed_wins'])} artı / {int(pnl['closed_losses'])} eksi); dolmayan limit: {int(counts['NO_FILL'])}; "
            f"çözümlenmemiş runner: {int(counts['RUNNER_UNRESOLVED'])}; veri boşluğu: {int(counts['DATA_GAP'])}",
            f"- Açık/gelecek verisi eksik: {int(counts['PENDING_OR_INSUFFICIENT_FUTURE'] + counts['OPEN_OR_INSUFFICIENT_FUTURE'])}; "
            f"kapasiteden elenen: {int(counts['CAPACITY_BLOCKED'])}; geçersiz kayıt: {int(counts['INVALID_SIGNAL'])}",
            f"- Tamamlananların tahmini net sonucu: {pnl['closed_net_r']:.3f}R",
            f"- Runner kısmi tahmini eklenince: {pnl['closed_net_r'] + pnl['realized_partial_r']:.3f}R",
            f"- Açık işlemlerin son kapanışa göre tahmini MTM sonucu (gerçekleşmemiş): {pnl['open_mtm_net_r']:.3f}R / {int(pnl['open_mtm_count'])} işlem",
            f"- TP2 aşamasında gerçekleşen kısmi tahmin (runner hariç): {pnl['realized_partial_r']:.3f}R",
            "",
        ])
    lines.extend(["## Aday bazında görünüm", "", "Aşağıdaki politika durumu, adayın o politikanın ayrı sanal portföyüne girip girmediğini gösterir.", "",
                  "| Gözlem (UTC) | Sembol | Yön | Temel defter | BTC filtresi | BTC + genişlik | Son fiyat durumu | Net R* | Kaynak |",
                  "|---|---|---|---|---|---|---|---:|---|"])
    for row in candidate_results:
        realized = f"{row['net_r']:.3f}" if row["net_r"] is not None and row["outcome"] == "CLOSED" else "-"
        mark = f"{row['mark_r']:.3f}" if row["mark_r"] is not None and row["outcome"] in {"OPEN_OR_INSUFFICIENT_FUTURE", "PENDING_OR_INSUFFICIENT_FUTURE"} else "-"
        state = row["outcome"].replace("_", " ")
        book = row["book_status"]
        def short_status(value):
            if not value:
                return "-"
            return value.replace("GATE_BLOCKED:", "Kapı: ").replace("CAPACITY_BLOCKED", "Kapasite dolu").replace("_", " ")
        baseline_status = short_status(book.get(POLICIES[0]))
        btc_status = short_status(book.get(POLICIES[1]))
        breadth_status = short_status(book.get(POLICIES[2]))
        shown = realized if realized != "-" else (mark if mark != "-" else "-")
        lines.append(f"| {row['observed']} | {row['symbol']} | {row['direction']} | {baseline_status} | {btc_status} | {breadth_status} | {state} | {shown} | {row['source']} |")
    lines.extend(["", "* Net R kapatılan sanal işlemler için tahmini kapanış sonucudur; açık işlemlerde yalnızca gerçekleşmemiş MTM yazılır. Kapasiteye takılan adayın fiyat sonucu sanal portföy toplamına katılmaz.", ""])
    report = "\n".join(lines)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(report, encoding="utf-8")
    print(report)
    print(f"saved_report: {args.output.resolve()}")


if __name__ == "__main__":
    main()
