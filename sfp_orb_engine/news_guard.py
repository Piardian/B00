"""
🌺 Begonya 00 - Kritik Haber Devre Kesicisi (News Guard)
Yüksek Etkili Ekonomik Haberlerde (CPI, NFP, FOMC vb.) İşlem Dondurma Kalkanı
"""

import json
import logging
from typing import Dict, Any, List, Optional
from datetime import datetime, timezone, timedelta
from pathlib import Path

from .config import CONFIG_DIR

logger = logging.getLogger("Begonya00.NewsGuard")
NEWS_FILE = CONFIG_DIR / "news_events.json"
DEFAULT_CALENDAR_CACHE_FILE = CONFIG_DIR.parent / "macro_engine" / "gateways" / "calendar_cache.json"
_CALENDAR_CURRENCY_SYMBOLS = {
    "EUR": ["EURUSD", "EURGBP", "EURJPY"],
    "GBP": ["GBPUSD", "EURGBP", "GBPJPY"],
}
_CALENDAR_MAX_AGE_SECONDS = 7 * 86400


class NewsGuard:
    def __init__(self, news_file: Optional[Path] = None, calendar_file: Optional[Path] = None):
        self.news_file = news_file or NEWS_FILE
        if calendar_file is not None:
            self.calendar_file: Optional[Path] = calendar_file
        elif news_file is None:
            self.calendar_file = DEFAULT_CALENDAR_CACHE_FILE
        else:
            self.calendar_file = None
        self._loaded_mtime: Optional[float] = None
        self._calendar_mtime: Optional[float] = None
        self._calendar_events: List[Dict[str, Any]] = []
        self.config_corrupt: bool = False
        self.config = self._load_news_config()
        self._load_calendar_events()

    def _load_news_config(self) -> Dict[str, Any]:
        if self.news_file.exists():
            try:
                self._loaded_mtime = self.news_file.stat().st_mtime
                data = json.loads(self.news_file.read_text(encoding="utf-8"))
                self.config_corrupt = False
                return data
            except Exception as e:
                self.config_corrupt = True
                logger.warning(f"news_events.json okunamadi: {e}")
                return {
                    "default_freeze_minutes_before": 15,
                    "default_freeze_minutes_after": 15,
                    "scheduled_events": [],
                }
        self._loaded_mtime = None
        self.config_corrupt = False
        return {
            "default_freeze_minutes_before": 15,
            "default_freeze_minutes_after": 15,
            "scheduled_events": [],
        }

    def _load_calendar_events(self) -> List[Dict[str, Any]]:
        if self.calendar_file is None or not self.calendar_file.exists():
            self._calendar_mtime = None
            self._calendar_events = []
            return self._calendar_events
        try:
            self._calendar_mtime = self.calendar_file.stat().st_mtime
            raw = json.loads(self.calendar_file.read_text(encoding="utf-8"))
            ts_str = raw.get("timestamp")
            if not ts_str:
                self._calendar_events = []
                return self._calendar_events
            cache_ts = datetime.fromisoformat(str(ts_str).replace("Z", "+00:00"))
            if cache_ts.tzinfo is None:
                cache_ts = cache_ts.replace(tzinfo=timezone.utc)
            age_s = (datetime.now(timezone.utc) - cache_ts).total_seconds()
            if age_s > _CALENDAR_MAX_AGE_SECONDS or age_s < -86400:
                self._calendar_events = []
                return self._calendar_events

            parsed: List[Dict[str, Any]] = []
            for idx, item in enumerate(raw.get("events", [])):
                impact = str(item.get("impact", "")).strip().upper()
                if impact not in ("HIGH", "CRITICAL"):
                    continue
                country = str(item.get("country", "")).strip().upper()
                if country not in ("USD", "EUR", "GBP"):
                    continue
                date_str = item.get("date")
                if not date_str:
                    continue
                ev_dt = datetime.fromisoformat(str(date_str).replace("Z", "+00:00"))
                if ev_dt.tzinfo is None:
                    ev_dt = ev_dt.replace(tzinfo=timezone.utc)
                ev_utc = ev_dt.astimezone(timezone.utc)
                title = str(item.get("title", "Ekonomik Haber")).strip() or "Ekonomik Haber"
                low_title = title.lower()
                after_mins = 50 if any(k in low_title for k in ("fomc", "rate", "ecb", "press conference")) else 15
                parsed.append({
                    "id": f"CAL_{country}_{ev_utc.strftime('%Y%m%d_%H%M')}_{idx}",
                    "name": f"{country} {title}",
                    "event_time_utc": ev_utc.isoformat().replace("+00:00", "Z"),
                    "currency": country,
                    "impact": impact,
                    "affects_all_symbols": country == "USD",
                    "affects_symbols": _CALENDAR_CURRENCY_SYMBOLS.get(country, []),
                    "freeze_minutes_before": 15,
                    "freeze_minutes_after": after_mins,
                })
            self._calendar_events = parsed
        except Exception as e:
            logger.warning(f"calendar_cache.json okunamadi: {e}")
            self._calendar_events = []
        return self._calendar_events

    def _merged_events(self) -> List[Dict[str, Any]]:
        static_events = list(self.config.get("scheduled_events", []))
        if not self._calendar_events:
            return static_events

        static_index = []
        for ev in static_events:
            t_str = ev.get("event_time_utc")
            if not t_str:
                continue
            try:
                t_dt = datetime.fromisoformat(str(t_str).replace("Z", "+00:00"))
                if t_dt.tzinfo is None:
                    t_dt = t_dt.replace(tzinfo=timezone.utc)
                static_index.append((ev.get("currency", "USD").upper(), t_dt.astimezone(timezone.utc)))
            except Exception:
                continue

        merged = list(static_events)
        for dyn in self._calendar_events:
            try:
                d_dt = datetime.fromisoformat(str(dyn["event_time_utc"]).replace("Z", "+00:00"))
                d_curr = dyn.get("currency", "USD").upper()
                if any(s_curr == d_curr and abs((s_dt - d_dt).total_seconds()) <= 600 for s_curr, s_dt in static_index):
                    continue
                merged.append(dyn)
            except Exception:
                continue
        return merged

    def check_freeze(self, symbol: str, now_utc: Optional[datetime] = None) -> Dict[str, Any]:
        """
        Guncel UTC zamani icin belirtilen sembolde haber dondurma korumasi olup olmadigini denetler.
        """
        if self.news_file.exists():
            try:
                mtime = self.news_file.stat().st_mtime
                if self._loaded_mtime != mtime:
                    self.config = self._load_news_config()
            except Exception:
                self.config = self._load_news_config()
        if self.calendar_file is not None and self.calendar_file.exists():
            try:
                cal_mtime = self.calendar_file.stat().st_mtime
                if self._calendar_mtime != cal_mtime:
                    self._load_calendar_events()
            except Exception:
                self._load_calendar_events()
        if self.config_corrupt:
            return {
                "is_frozen": True,
                "event_id": "NEWS_CONFIG_CORRUPT",
                "event_name": "news_events.json bozuk",
                "impact": "CRITICAL",
                "phase": "CONFIG_ERROR",
                "minutes_away": 0.0,
                "reason": "Haber kalkanı dosyası bozuk olduğu için güvenlik kilidi aktif (Fail-Closed).",
            }
        if now_utc is None:
            now_utc = datetime.now(timezone.utc)
        elif now_utc.tzinfo is None:
            now_utc = now_utc.replace(tzinfo=timezone.utc)
        events = self._merged_events()
        freeze_before = self.config.get("default_freeze_minutes_before", 15)
        freeze_after = self.config.get("default_freeze_minutes_after", 15)

        clean_sym = symbol.replace("/", "").replace("-", "").upper()

        for ev in events:
            ev_time_str = ev.get("event_time_utc")
            if not ev_time_str:
                continue

            try:
                # ISO format parse
                ev_time = datetime.fromisoformat(ev_time_str.replace("Z", "+00:00"))
                # Sembol etkileniyor mu?
                affects_all = ev.get("affects_all_symbols", False)
                affects_list = [s.upper() for s in ev.get("affects_symbols", [])]
                ev_currency = ev.get("currency", "USD").upper()

                symbol_affected = affects_all or (clean_sym in affects_list) or (ev_currency in clean_sym)
                if not symbol_affected:
                    continue

                # Zaman aralığı kontrolü
                custom_before = ev.get("freeze_minutes_before", freeze_before)
                custom_after = ev.get("freeze_minutes_after", freeze_after)

                window_start = ev_time - timedelta(minutes=custom_before)
                window_end = ev_time + timedelta(minutes=custom_after)

                if window_start <= now_utc <= window_end:
                    minutes_diff = round((ev_time - now_utc).total_seconds() / 60.0, 1)
                    phase = "ÖNCESİ" if minutes_diff > 0 else "SONRASI"
                    diff_abs = abs(minutes_diff)

                    return {
                        "is_frozen": True,
                        "event_id": ev.get("id"),
                        "event_name": ev.get("name", "Kritik Haber"),
                        "impact": ev.get("impact", "CRITICAL"),
                        "phase": phase,
                        "minutes_away": diff_abs,
                        "reason": f"Kritik Haber Kalkanı Aktif: {ev.get('name')} ({diff_abs} dk {phase})",
                    }

            except Exception as e:
                logger.debug(f"Haber zamani ayrirma hatasi: {e}")

        return {
            "is_frozen": False,
            "event_name": None,
            "reason": "Haber kalkanı temiz (İşlem yapılabilir).",
        }
