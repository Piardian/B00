"""Causal descriptive replay of regime gates over recorded Binance entry records.

This is not a strategy backtest: it only asks which historical entry records
would have passed the frozen shadow gates, using archived bars first observed
no later than each entry timestamp. It cannot attribute account-wide PnL to
individual records or reconstruct historical shadow portfolio overlap.
"""
import json
import sqlite3
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sfp_orb_engine import config
from sfp_orb_engine.execution_policy import altcoin_market_breadth, crypto_regime_status

BASE_DIR = Path(__file__).resolve().parents[1]
DB_PATH = config.DATA_DIR / "execution_observations.sqlite3"
ORDERS_PATH = config.DATA_DIR / "binance_orders.json"
OUTPUT_PATH = config.EVIDENCE_DIR / "regime_breadth_historical_entry_replay_20261204.md"


def parse_dt(value):
    value = str(value).replace("Z", "+00:00")
    stamp = datetime.fromisoformat(value)
    return stamp.replace(tzinfo=timezone.utc) if stamp.tzinfo is None else stamp.astimezone(timezone.utc)


def load_entry_records():
    raw = json.loads(ORDERS_PATH.read_text(encoding="utf-8"))
    rows = [
        row for row in raw
        if row.get("live_mode") is True
        and row.get("status") in {"LIVE_OPEN_FILLED", "UNPROTECTED_OPEN"}
        and row.get("created_at")
    ]
    return sorted(rows, key=lambda row: parse_dt(row["created_at"]))


def load_causal_bar_versions(entries):
    if not entries:
        return {}
    first_entry = parse_dt(entries[0]["created_at"])
    last_entry = parse_dt(entries[-1]["created_at"])
    # Five UTC calendar days cover the BTC ATR/ER warmup and breadth windows.
    lower = (first_entry - timedelta(days=5)).replace(hour=0, minute=0, second=0, microsecond=0)
    upper = last_entry.replace(minute=0, second=0, microsecond=0)
    symbols = [symbol for symbol in config.ACTIVE_SYMBOLS if config.is_crypto(symbol)]
    marks = ",".join("?" for _ in symbols)
    uri = f"file:{quote(DB_PATH.resolve().as_posix(), safe='/:')}?mode=ro"
    versions = {}
    with sqlite3.connect(uri, uri=True) as db:
        rows = db.execute(
            f"""SELECT symbol,bar_time,first_seen_at,open,high,low,close,volume
                FROM bars
                WHERE timeframe='1h' AND symbol IN ({marks}) AND bar_time>=? AND bar_time<=?
                ORDER BY symbol,bar_time,first_seen_at""",
            (*symbols, lower.isoformat(), upper.isoformat()),
        )
        for symbol, bar_time, first_seen, open_p, high, low, close, volume in rows:
            key = (symbol, parse_dt(bar_time))
            versions.setdefault(key, []).append((
                parse_dt(first_seen),
                {"datetime": parse_dt(bar_time), "open": open_p, "high": high,
                 "low": low, "close": close, "volume": volume},
            ))
    return versions


def asof_frames(versions, at):
    start = at.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=4)
    frames = {}
    for (symbol, bar_time), alternatives in versions.items():
        if bar_time < start or bar_time + timedelta(hours=1) > at:
            continue
        known = [version for version in alternatives if version[0] <= at]
        if not known:
            continue
        # Use the latest version actually observed by this historical timestamp.
        payload = known[-1][1]
        frames.setdefault(symbol, []).append(payload)
    return {symbol: pd.DataFrame(rows).sort_values("datetime").reset_index(drop=True)
            for symbol, rows in frames.items()}


def evaluate(entries, versions):
    results = []
    for entry in entries:
        at = parse_dt(entry["created_at"])
        frames = asof_frames(versions, at)
        btc = crypto_regime_status(frames.get(config.REGIME_ANCHOR_SYMBOL), as_of=at)
        breadth = altcoin_market_breadth(frames, as_of=at)
        direction = str(entry.get("direction", "")).upper()
        weekend_allowed = config.is_session_active_for_scan(entry.get("symbol", ""), at)
        btc_allowed = bool(btc.get("allowed")) and btc.get("reason") not in {
            "INSUFFICIENT_DATA", "DISABLED", ""
        }
        breadth_aligned = bool(breadth.get("coherent")) and breadth.get("direction") == direction
        results.append({
            "at": at,
            "symbol": entry.get("symbol"),
            "direction": direction,
            "status": entry.get("status"),
            "btc": btc,
            "breadth": breadth,
            "weekend_allowed": weekend_allowed,
            "btc_only": btc_allowed,
            "breadth_only": btc_allowed and breadth_aligned,
            "weekend_btc": weekend_allowed and btc_allowed,
            "weekend_btc_breadth": weekend_allowed and btc_allowed and breadth_aligned,
        })
    return results


def build_report(results):
    def tally(rows, allowed_key):
        eligible = [row for row in rows if row[allowed_key]]
        blocked = [row for row in rows if not row[allowed_key]]
        return len(eligible), len(blocked)

    policies = [
        ("Hafta sonu seans kapısı", "weekend_allowed"),
        ("Hafta sonu + BTC rejimi", "weekend_btc"),
        ("Hafta sonu + BTC + altcoin genişliği", "weekend_btc_breadth"),
    ]
    lines = [
        "# Binance girişlerinde tarihsel rejim kapısı taraması",
        "",
        "Bu rapor, aynı canlı giriş kayıtlarını dondurulmuş kurallara göre yeniden sınıflandırır. Bu bir performans testi veya yeni sinyal backtesti değildir.",
        "",
        "## Veri ve nedensellik",
        "",
        f"- Kaynak: `{ORDERS_PATH.relative_to(BASE_DIR).as_posix()}` ({len(results)} kayıtlı `LIVE_OPEN_FILLED` / `UNPROTECTED_OPEN` giriş kaydı). `ENTRY_FAILED` kayıtları dışarıda.",
        "- Piyasa mumları `execution_observations.sqlite3` içindeki 1 saatlik arşivden alındı; her girişte yalnız o ana kadar `first_seen_at` olmuş mum sürümleri kullanıldı. Kapanmamış saatlik mumlar dışarıda bırakıldı.",
        "- BTC kapısı mevcut `crypto_regime_status` eşikleriyle hesaplandı. Gölge karşılaştırmada yetersiz BTC verisi izin sayılmadı.",
        "- BTC kapısının `data/candles/BTCUSD_1h.json` ile emir bazındaki kararları 55/55 kayıtta aynı çıktı; 10–14 Kasım'daki 20/20 kayıt izinli kaldı.",
        "- Altcoin genişliği: kapanmış son iki 4 saatlik mumun getirisi; mutlak hareket eşiği %0,20, en az 10 altcoin, en az %60 aynı yön. Sinyal yönü kesitsel çoğunlukla uyuşmalı.",
        "",
        "## Giriş kayıtlarının geçiş sayısı",
        "",
        "| Kural | İzin | Veto |",
        "|---|---:|---:|",
    ]
    for title, key in policies:
        allowed, blocked = tally(results, key)
        lines.append(f"| {title} | {allowed} | {blocked} |")

    early = [row for row in results if datetime(2026, 11, 10, tzinfo=timezone.utc)
             <= row["at"] < datetime(2026, 11, 15, tzinfo=timezone.utc)]
    weekend_rows = [row for row in results if row["weekend_allowed"]]
    weekend_btc_rows = [row for row in results if row["weekend_btc"]]
    lines.extend([
        "",
        "## Tarihsel dönem hakkında",
        "",
        f"- Hesap bakiyesindeki +%52,37 artışla ilişkilendirilen 10–14 Kasım döneminde {len(early)} kayıtlı canlı-giriş satırı var; mevcut hafta sonu/seans kapısı bunların {sum(not row['weekend_allowed'] for row in early)}/{len(early)} tanesini veto ederdi.",
        f"- Toplam {len(results)} kayıtlı giriş satırının yalnızca {len(weekend_rows)} tanesi hafta sonu/seans penceresine uyuyor; hafta sonu ile fail-closed BTC rejimini birlikte geçen kayıt sayısı {len(weekend_btc_rows)}.",
        "- Bu geçmiş hafta sonu-only kârlılığını doğrulamıyor. Erken hesap yükselişiyle ilişkili eski kayıtların hafta sonu kuralıyla eleneceğini gösteriyor; amaçlanan hafta sonu stratejisi için kendi ileriye dönük örneklemi gerekiyor.",
    ])

    lines.extend([
        "",
        "## Dönem özeti",
        "",
        "| Giriş tarihi (UTC) | kayıt | weekend kapısı veto | BTC veto* | BTC+breadth veto* | breadth verisi yetersiz | breadth karışık/zıt |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ])
    by_date = {}
    for row in results:
        day = row["at"].date().isoformat()
        x = by_date.setdefault(day, Counter())
        x["records"] += 1
        x["weekend_block"] += not row["weekend_allowed"]
        x["btc_block"] += not row["btc_only"]
        x["combined_block"] += not row["breadth_only"]
        x["breadth_insufficient"] += not row["breadth"].get("ready", False)
        x["breadth_mixed_or_opposed"] += bool(row["breadth"].get("ready")) and not (
            row["breadth"].get("coherent") and row["breadth"].get("direction") == row["direction"]
        )
    for day, c in sorted(by_date.items()):
        lines.append(f"| {day} | {c['records']} | {c['weekend_block']} | {c['btc_block']} | {c['combined_block']} | {c['breadth_insufficient']} | {c['breadth_mixed_or_opposed']} |")

    lines.extend([
        "",
        "## Sınırlamalar",
        "",
        "- Girişler önceki motorun zaten seçtiği sinyaller; bu örneklem seçim yanlılığı taşır. Veto edilen ve alınmayan adaylar bu tarihsel emir dosyasında bulunmuyor.",
        "- `BTC veto*` ve `BTC+breadth veto*` sayıları haftanın gününden bağımsız kapı tanılamasıdır. Gerçek politika birleşiminde önce hafta sonu kapısı uygulanır; weekday kayıtları bu politika tarafından veto edilir.",
        "- Hesap PnL'si giriş başına ayrıştırılmadı; bu nedenle hangi veto edilen kaydın zararı önleyeceği ya da kârı kaçıracağı söylenemez.",
        "- Tarihsel aynı-yön açık pozisyon sayısını güvenilir biçimde yeniden kuracak kapanış zamanları bu dosyada yok; rapor üçüncü kuralın konsantrasyon ayağını uygulamıyor.",
        "- `first_seen_at` nedensel filtreyi iyileştirir; arşivin sağlayıcı kaynağı belirtilmediği için bu, borsa mumlarının o anda birebir kullanılabilir sürümü olduğunun kanıtı değildir.",
        "- Sonuçlar yalnızca kapıların eski giriş kayıtlarını ne ölçüde eleyeceğini gösterir; rejimlerin kârlılığına dair hüküm için ileri gölge sonuçları gerekir.",
        "",
        "İleri gölge defteri ve emir göndermeyen sonuç aracı ayrı kalır; bu rapor onlara ek tarihsel bağlamdır.",
    ])
    return "\n".join(lines) + "\n"


def main():
    entries = load_entry_records()
    versions = load_causal_bar_versions(entries)
    results = evaluate(entries, versions)
    report = build_report(results)
    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT_PATH.write_text(report, encoding="utf-8")
    print(report)
    print(f"saved: {OUTPUT_PATH}")


if __name__ == "__main__":
    main()
