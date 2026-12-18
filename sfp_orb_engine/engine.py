"""
🌺 Begonya 00 - Ana Orkestrasyon ve Islem Motoru (Engine Core)
SFP + Hacim/ATR Anomalisi, ORB Seans Motoru, News Guard ve Outcome Tracker Koordinasyonu
"""

import time
import json
import logging
import signal
import sys
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Dict, Any, List, Optional
from datetime import datetime, timezone
import pandas as pd

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

from .config import (
    ACTIVE_SYMBOLS,
    PRIMARY_TIMEFRAME,
    SCAN_INTERVAL_SECONDS,
    SIGNAL_COOLDOWN_MINUTES,
    DATA_DIR,
    TELEMETRY_DIR,
    is_market_open,
    is_session_active_for_scan,
    is_crypto,
    EXCLUDED_SFP_SYMBOLS,
    WEEKEND_ORB_ENABLED,
)
from .data_provider import MarketDataProvider
from .volume_anomaly import VolumeAnomalyDetector
from .sfp_detector import SFPDetector
from .orb_detector import ORBDetector
from .macro_gate_client import MacroGateClient
from .chart_renderer import ChartRenderer
from .telegram_notifier import TelegramNotifier
from .news_guard import NewsGuard
from .outcome_tracker import OutcomeTracker
from .execution_policy import completed_bars, higher_timeframe_trend, validate_signal, risk_rejection, utc_time
from . import config
from .execution_observer import ExecutionObserver

logging.basicConfig(
    level=logging.INFO,
    format="[%(asctime)s] [%(name)s] [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("Begonya00.Engine")

HISTORY_FILE = DATA_DIR / "signal_history.json"
RUNTIME_LOCK_FILE = DATA_DIR / "runtime.lock"


class BegonyaEngine:
    def __init__(self, symbols: Optional[List[str]] = None):
        self.symbols = symbols or ACTIVE_SYMBOLS
        self.data_provider = MarketDataProvider()
        self.vol_detector = VolumeAnomalyDetector()
        self.sfp_detector = SFPDetector(volume_detector=self.vol_detector)
        self.orb_detector = ORBDetector(volume_detector=self.vol_detector)
        self.macro_client = MacroGateClient()
        self.chart_renderer = ChartRenderer()
        self.notifier = TelegramNotifier()
        self.news_guard = NewsGuard()
        self.outcome_tracker = OutcomeTracker(notifier=self.notifier, enable_binance_executor=False)
        self.signal_history = self._load_history()
        self._is_running = True
        try:
            self.diagnostics = ExecutionObserver()
            self._observe("archive_trades", self.outcome_tracker.closed_trades)
        except Exception as exc:
            self.diagnostics = None
            logger.warning("Passive observation unavailable: %s", exc)

    def _observe(self, method, *args):
        observer = getattr(self, "diagnostics", None)
        if observer is not None:
            try:
                return getattr(observer, method)(*args)
            except Exception as exc:
                logger.warning("Passive observation failed (%s): %s", method, exc)

    def _load_history(self) -> Dict[str, Any]:
        if HISTORY_FILE.exists():
            try:
                return json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
            except Exception:
                pass
        return {}

    def _save_history(self):
        try:
            HISTORY_FILE.write_text(json.dumps(self.signal_history, indent=2, default=str), encoding="utf-8")
        except Exception as e:
            logger.warning(f"Sinyal gecmisi kaydedilemedi: {e}")

    def _is_on_cooldown(self, symbol: str, strategy: str, direction: str, candle_time: Optional[str] = None) -> bool:
        # 1. Aynı bar/mum için TEKRAR ASLA sinyal gönderme (Kalıcı çift sinyal önleme)
        if candle_time:
            candle_key = f"{symbol}_{strategy}_{direction}_{candle_time}"
            if candle_key in self.signal_history:
                return True

        # 2. Zaman bazlı cooldown (30 dakika)
        key = f"{symbol}_{strategy}_{direction}"
        if key in self.signal_history:
            last_ts = self.signal_history[key].get("timestamp", 0)
            elapsed_min = (time.time() - last_ts) / 60.0
            if elapsed_min < SIGNAL_COOLDOWN_MINUTES:
                return True
        return False

    def _record_signal_in_history(self, symbol: str, strategy: str, direction: str, signal_data: Dict[str, Any]):
        key = f"{symbol}_{strategy}_{direction}"
        now_ts = time.time()
        record = {
            "timestamp": now_ts,
            "time_str": datetime.now().isoformat(),
            "signal": signal_data,
        }
        self.signal_history[key] = record
        if strategy.startswith('ORB'):
            from .execution_policy import orb_daily_key
            self.signal_history[orb_daily_key(symbol, datetime.now(timezone.utc))] = record

        candle_time = signal_data.get("candle_time") or signal_data.get("datetime") or signal_data.get("timestamp")
        if candle_time:
            candle_key = f"{symbol}_{strategy}_{direction}_{candle_time}"
            self.signal_history[candle_key] = record

        self._save_history()

    def _log_telemetry(self, event_type: str, payload: Dict[str, Any]):
        try:
            log_line = {
                "timestamp": datetime.now().isoformat(),
                "event": event_type,
                "data": payload,
            }
            log_file = TELEMETRY_DIR / "engine_telemetry.jsonl"
            with open(log_file, "a", encoding="utf-8") as f:
                f.write(json.dumps(log_line, default=str) + "\n")
        except Exception:
            pass

    def scan_symbol(self, symbol: str, prefetched: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
        """
        Tek bir sembol icin barlari ceker, haber kontrolu yapar, SFP & ORB tarar
        ve acik islemlerin kâr/zarar takibini gerceklestirir.
        """
        # Lifecycle tracking always precedes news, session and entry exclusions.
        active = self.outcome_tracker.has_active_trade(symbol)
        scanning = is_market_open(symbol) and is_session_active_for_scan(symbol)
        observing = bool(self._observe("needs_capture", symbol))
        if not active and not scanning and not observing:
            self._log_telemetry("SCAN_SKIPPED", {"symbol": symbol, "reason": "SESSION_OR_MARKET_CLOSED"})
            return None
        if active or scanning or observing:
            micro_limit = 1000 if (active or observing) else 120
            raw_micro = (
                prefetched["micro"]
                if (prefetched is not None and "micro" in prefetched)
                else self.data_provider.fetch_candles(symbol, interval="1m", outputsize=micro_limit)
            )
            micro = completed_bars(raw_micro, 1)
            self._observe("archive_bars", symbol, "1m", micro)
            if micro.empty:
                self._log_telemetry("TRACKING_DATA_UNAVAILABLE", {"symbol": symbol})
                return None
            if active:
                trades = [t for t in self.outcome_tracker.active_trades if t["symbol"] == symbol]
                cursors = [utc_time(t.get("last_processed_bar") or t["opened_at"],
                                    legacy_local=not bool(t.get("last_processed_bar"))) for t in trades]
                replay = micro[micro.datetime >= min(cursors)]
                df_15m_active = None
                if any(
                    t.get("trailing_mode") == "POST_TP2_RUNNER"
                    and t.get("status") in ("TP1_HIT", "TRAILING_ACTIVE")
                    for t in trades
                ):
                    try:
                        raw_15m = (
                            prefetched["df"]
                            if (prefetched is not None and "df" in prefetched)
                            else self.data_provider.fetch_candles(symbol, interval=PRIMARY_TIMEFRAME, outputsize=120)
                        )
                        cand_15m = completed_bars(raw_15m, 15) if raw_15m is not None else None
                        if cand_15m is not None and not cand_15m.empty:
                            df_15m_active = cand_15m
                    except Exception:
                        df_15m_active = None
                for bar in replay.to_dict(orient="records"):
                    if df_15m_active is not None:
                        ev_ts = pd.Timestamp(utc_time(bar["datetime"])) + pd.Timedelta(minutes=1)
                        closed_15m = df_15m_active[
                            pd.to_datetime(df_15m_active["datetime"], utc=True) + pd.Timedelta(minutes=15) <= ev_ts
                        ]
                        self.outcome_tracker.check_trade_progress(symbol, bar, df_15m=closed_15m)
                    else:
                        self.outcome_tracker.check_trade_progress(symbol, bar)
                    self._observe("archive_trades", trades)
                    if any(t.get("tracking_gap_at") for t in trades) or not self.outcome_tracker.has_active_trade(symbol):
                        break
            if self.outcome_tracker.has_active_trade(symbol):
                return None
            max_micro_age = 300 if is_crypto(symbol) else 1800
            if (pd.Timestamp.now(tz="UTC") - micro.iloc[-1].datetime).total_seconds() > max_micro_age:
                self._log_telemetry("SCAN_SKIPPED", {"symbol": symbol, "reason": "STALE_MICRO", "last_bar": str(micro.iloc[-1].datetime)})
                return None
        if not scanning:
            return None
        clean_sym = symbol.replace("/", "").replace("-", "").upper()
        if clean_sym in {ex.replace("/", "").replace("-", "").upper() for ex in EXCLUDED_SFP_SYMBOLS}:
            return None
        btc_regime = (prefetched or {}).get("btc_regime") if is_crypto(symbol) else None
        if is_crypto(symbol):
            from . import config as _cfg
            from .execution_policy import crypto_regime_status
            if btc_regime is None and getattr(_cfg, "ENABLE_MARKET_REGIME_FILTER", True) and getattr(self, "data_provider", None) is not None:
                anchor_sym = getattr(_cfg, "REGIME_ANCHOR_SYMBOL", "BTC/USD")
                anchor_hourly = (
                    prefetched["hourly"]
                    if (prefetched is not None and "hourly" in prefetched and symbol == anchor_sym)
                    else self.data_provider.fetch_candles(anchor_sym, interval="1h", outputsize=200)
                )
                btc_regime = crypto_regime_status(anchor_hourly)
        news_check = self.news_guard.check_freeze(symbol)
        if news_check["is_frozen"]:
            self._log_telemetry("SCAN_SKIPPED", {"symbol": symbol, "reason": "NEWS_FREEZE"})
            return None
        raw_df = (
            prefetched["df"]
            if (prefetched is not None and "df" in prefetched)
            else self.data_provider.fetch_candles(symbol, interval=PRIMARY_TIMEFRAME, outputsize=300)
        )
        df = completed_bars(raw_df, 15)
        self._observe("archive_bars", symbol, "15m", df)
        if len(df) < 25:
            self._log_telemetry("SCAN_SKIPPED", {"symbol": symbol, "reason": "INSUFFICIENT_PRIMARY_BARS", "count": len(df)})
            return None
        last_bar_dict = df.iloc[-1].to_dict()
        hourly = (
            prefetched["hourly"]
            if (prefetched is not None and "hourly" in prefetched)
            else self.data_provider.fetch_candles(symbol, interval="1h", outputsize=1000)
        )
        self._observe("archive_bars", symbol, "1h", hourly)
        htf_trend = higher_timeframe_trend(hourly, df.iloc[-1].datetime + pd.Timedelta(minutes=15))
        require_pro_trend = config.REQUIRE_PRO_TREND_AAA or (
            is_crypto(symbol) and getattr(config, "CRYPTO_REQUIRE_PRO_TREND", False)
        )
        if require_pro_trend and htf_trend not in {"BULLISH", "BEARISH"}:
            self._log_telemetry("HTF_NOT_READY", {"symbol": symbol, "trend": htf_trend})
            return None

        # 3c. Bayat Mum (Stale Candle) Kalkanı:
        # Son mum zamanı güncel UTC saatinden 45 dakikadan daha eskiyse sinyal taranmaz!
        # Böylece gecikmeli veri sağlayıcılarından kaynaklanan hayali/geçmiş sinyaller engellenir.
        try:
            raw_dt = last_bar_dict.get("datetime")
            if raw_dt is not None:
                last_dt = pd.to_datetime(raw_dt)
                if getattr(last_dt, "tzinfo", None) is None:
                    last_dt = last_dt.tz_localize("UTC") if hasattr(last_dt, "tz_localize") else last_dt.replace(tzinfo=timezone.utc)
                now_utc = datetime.now(timezone.utc)
                age_minutes = (now_utc - last_dt).total_seconds() / 60.0
                if age_minutes > 45.0:
                    self._log_telemetry("SCAN_SKIPPED", {"symbol": symbol, "reason": "STALE_PRIMARY", "age_minutes": age_minutes})
                    logger.warning(f"⚠️ Bayat Veri Reddedildi: {symbol} son bar {age_minutes:.1f} dk eski ({last_dt}). Tarama atlandı.")
                    return None
        except Exception as e:
            logger.debug(f"Bayat mum kontrolü esnasında hata: {e}")

        # 4. SFP + Hacim/ATR Anomalisi Taraması (PDH/PDL Öncelikli)
        sfp_res = self.sfp_detector.detect_sfp(df, symbol, htf_trend=htf_trend)
        if sfp_res:
            if is_crypto(symbol):
                excl_hours = tuple(getattr(config, "CRYPTO_EXCLUDED_HOURS_UTC", ()) or ())
                if excl_hours and sfp_res.get("datetime") is not None:
                    try:
                        bar_dt = pd.to_datetime(sfp_res["datetime"])
                        if bar_dt.tzinfo is None:
                            bar_dt = bar_dt.tz_localize("UTC")
                        else:
                            bar_dt = bar_dt.tz_convert("UTC")
                        close_hour = int((bar_dt + pd.Timedelta(minutes=15)).hour)
                        if close_hour in excl_hours:
                            self._log_telemetry("SCAN_SKIPPED", {
                                "symbol": symbol,
                                "reason": "CRYPTO_EXCLUDED_HOUR_UTC",
                                "close_hour_utc": close_hour,
                            })
                            return None
                    except Exception:
                        pass
                if getattr(config, "CRYPTO_BLOCK_OPPOSING_BTC_4H", False):
                    btc_htf_trend = (prefetched or {}).get("btc_htf_trend")
                    if btc_htf_trend is None and getattr(self, "data_provider", None) is not None:
                        try:
                            anchor_sym = getattr(config, "REGIME_ANCHOR_SYMBOL", "BTC/USD")
                            anchor_hourly = (
                                hourly
                                if symbol == anchor_sym
                                else self.data_provider.fetch_candles(anchor_sym, interval="1h", outputsize=900)
                            )
                            if isinstance(anchor_hourly, pd.DataFrame) and not anchor_hourly.empty:
                                btc_htf_trend = higher_timeframe_trend(
                                    anchor_hourly,
                                    df.iloc[-1].datetime + pd.Timedelta(minutes=15),
                                )
                        except Exception:
                            btc_htf_trend = None
                    if (
                        (btc_htf_trend == "BULLISH" and sfp_res["direction"] == "SHORT")
                        or (btc_htf_trend == "BEARISH" and sfp_res["direction"] == "LONG")
                    ):
                        self._log_telemetry("SCAN_SKIPPED", {
                            "symbol": symbol,
                            "reason": "BTC_4H_OPPOSING_TREND",
                            "btc_htf_trend": btc_htf_trend,
                            "direction": sfp_res["direction"],
                        })
                        return None
                if btc_regime and not btc_regime.get("allowed", True):
                    self._process_candidate(
                        df, sfp_res, shadow_only=True, btc_regime=btc_regime,
                        market_breadth=(prefetched or {}).get("market_breadth"),
                    )
                    self._log_telemetry("SCAN_SKIPPED", {
                        "symbol": symbol,
                        "reason": f"MARKET_REGIME_{btc_regime.get('reason', 'BLOCKED')}",
                        "atr_pct": btc_regime.get("atr_pct"),
                        "er12": btc_regime.get("er12"),
                        "shadow_candidate_recorded": True,
                    })
                    return sfp_res
            pool_lbl = sfp_res.get("pool_label", "Swing")
            logger.info(f"🎯 SFP Tespit Edildi: {symbol} -> {sfp_res['direction']} [{sfp_res['grade']} | {pool_lbl}]")
            self._process_candidate(
                df, sfp_res, btc_regime=btc_regime,
                market_breadth=(prefetched or {}).get("market_breadth"),
            )
            return sfp_res

        # 5. ORB Seans Motoru Taraması
        # Hafta Sonu Kuralı: Hafta sonu kripto piyasasında düşük hacimli yatay bant nedeniyle
        # sahte kırılımları (fakeout) önlemek için ORB modeli kesin olarak devre dışıdır.
        # Hafta sonu YALNIZCA SFP (Likidite Avı & Hacim Anomalisi) modeli çalışır!
        dt_utc = datetime.now(timezone.utc)
        is_weekend = dt_utc.weekday() in [5, 6]
        if not is_weekend or WEEKEND_ORB_ENABLED:
            orb_res = self.orb_detector.detect_orb(df, symbol, hourly_history=hourly,
                as_of=datetime.now(timezone.utc))
            if orb_res:
                orb_res["htf_trend"] = htf_trend
                if is_crypto(symbol):
                    if btc_regime and not btc_regime.get("allowed", True):
                        self._process_candidate(
                            df, orb_res, shadow_only=True, btc_regime=btc_regime,
                            market_breadth=(prefetched or {}).get("market_breadth"),
                        )
                        self._log_telemetry("SCAN_SKIPPED", {
                            "symbol": symbol,
                            "reason": f"MARKET_REGIME_{btc_regime.get('reason', 'BLOCKED')}",
                            "atr_pct": btc_regime.get("atr_pct"),
                            "er12": btc_regime.get("er12"),
                            "shadow_candidate_recorded": True,
                        })
                        return orb_res
                expected = "BULLISH" if orb_res["direction"] == "LONG" else "BEARISH"
                if htf_trend == expected:
                    orb_res["grade"] = "AAA (HTF ORB)"
                    orb_res["trend_alignment"] = "PRO_TREND"
                logger.info(f"⚡ ORB Kırılımı Tespit Edildi: {symbol} -> {orb_res['direction']} [{orb_res['grade']}]")
                self._process_candidate(
                    df, orb_res, btc_regime=btc_regime,
                    market_breadth=(prefetched or {}).get("market_breadth"),
                )
                return orb_res

        self._log_telemetry("NO_SETUP", {"symbol": symbol, "last_bar": str(df.iloc[-1].datetime), "htf_trend": htf_trend})
        return None

    def _process_candidate(
        self,
        df,
        candidate: Dict[str, Any],
        *,
        shadow_only: bool = False,
        btc_regime: Optional[Dict[str, Any]] = None,
        market_breadth: Optional[Dict[str, Any]] = None,
    ):
        symbol = candidate["symbol"]
        strategy = candidate["strategy"]
        direction = candidate["direction"]

        rejection = validate_signal(candidate)
        if rejection:
            self._log_telemetry("ENTRY_POLICY_REJECTED", {"symbol": symbol, "reason": rejection})
            return

        if strategy.startswith('ORB'):
            from .execution_policy import orb_daily_attempt_used
            now = datetime.now(timezone.utc)
            deadline = candidate.get('entry_deadline_utc')
            if deadline and now >= utc_time(deadline):
                self._log_telemetry('ORB_ENTRY_WINDOW_CLOSED', {'symbol': symbol})
                return
            if orb_daily_attempt_used(symbol, now, self.signal_history,
                    self.outcome_tracker.active_trades + self.outcome_tracker.closed_trades):
                self._log_telemetry('ORB_DAILY_ATTEMPT_LIMIT', {'symbol': symbol})
                return

        # 0. Mum Bayatlık Kontrolü:
        # 15m candle_dt bar AÇILIŞ zamanıdır (ör. 14:15 barı 14:30'da kapanır).
        # Kapanışta MARKET emir atan sinyaller kapasite/kuyruk yüzünden 5 dk'dan fazla gecikirse
        # fiyat TP'ye doğru kaçmış olacağından bayat kovalamayı önlemek için elenir (LIMIT/ORB için 45 dk).
        candle_dt = candidate.get("candle_time") or candidate.get("datetime")
        if candle_dt:
            try:
                c_time = pd.to_datetime(candle_dt)
                if c_time.tzinfo is not None:
                    c_time = c_time.tz_convert("UTC").tz_localize(None)
                now_utc = datetime.utcnow()
                age_minutes = (now_utc - c_time).total_seconds() / 60.0
                is_limit_order = bool(candidate.get("is_limit", True))
                max_age_min = (
                    float(getattr(config, "LIMIT_SIGNAL_MAX_AGE_MINUTES", 45.0))
                    if is_limit_order
                    else float(getattr(config, "MARKET_SIGNAL_MAX_AGE_MINUTES", 20.0))
                )
                if age_minutes > max_age_min:
                    logger.info(
                        f"⏳ Bayat {'LIMIT' if is_limit_order else 'MARKET'} mum "
                        f"({age_minutes:.1f} dk > {max_age_min:.0f} dk) sinyali elendi: {symbol} {strategy} {c_time}"
                    )
                    self._log_telemetry("STALE_SIGNAL_DROPPED", {
                        "symbol": symbol,
                        "strategy": strategy,
                        "direction": direction,
                        "is_limit": is_limit_order,
                        "age_minutes": round(age_minutes, 2),
                        "max_age_minutes": max_age_min,
                        "candle_time": str(candle_dt),
                    })
                    return
            except Exception:
                pass

        # 0b. Aktif Pozisyon Çift Kontrolü (Aynı sembolde ikinci açık pozisyon açılamaz)
        duplicate_active_symbol = self.outcome_tracker.has_active_trade(symbol)
        if duplicate_active_symbol and not is_crypto(symbol):
            logger.info(f"🛡️ Aktif açık işlem var ({symbol}). Yeni sinyal reddedildi.")
            return

        # 0c. Karşı-Trend Kalkanı (Counter-Trend Filter)
        trend_align = candidate.get("trend_alignment")
        if trend_align == "COUNTER_TREND" and "Ultra" not in candidate.get("grade", ""):
            logger.info(f"🛡️ Karşı-Trend Engeli: {symbol} {strategy} {direction} ana trende zıt olduğu için elendi.")
            return

        # 0d. Yetersiz Risk Mesafesi Koruması (Sıfır Risk / Hatalı İğne Stop Engeli)
        entry_val = float(candidate.get("entry", 0.0))
        risk_val = float(candidate.get("risk_pips", 0.0))
        if entry_val <= 0 or risk_val <= 0 or (risk_val / entry_val) < 0.00002:
            logger.info(f"🛡️ Yetersiz Risk Mesafesi ({symbol} risk={risk_val}, entry={entry_val}). Elendi.")
            return

        # 1. Grade Filtresi (Yalnızca Grade A+ ve Üzeri: AAA ve A+ Sinyalleri Kabul Edilir)
        grade = candidate.get("grade", "B")
        if not (grade.startswith("AAA") or grade.startswith("A+")):
            logger.info(f"ℹ️ Grade A+ altı sinyal ({grade}) elendi: {symbol} {strategy} {direction}")
            return

        # 2. Cooldown ve Tekrarlayan Mum Kontrolü (Aynı muma 2. kez sinyal atılmaz)
        candle_time_str = str(candidate.get("candle_time") or candidate.get("datetime") or candidate.get("timestamp") or "")
        if self._is_on_cooldown(symbol, strategy, direction, candle_time=candle_time_str):
            logger.info(f"⏳ Cooldown aktif ({symbol} {strategy} {direction}). Bildirim atlanıyor.")
            return

        # 3. Makro Yönetişim Kapısı Değerlendirmesi
        macro_eval = self.macro_client.evaluate_gate(symbol, direction)
        if not macro_eval["allowed"]:
            logger.warning(
                f"🛡️ Makro Kapı Engeli: {symbol} {direction} VETO edildi. Sebep: {macro_eval['reason']}"
            )
            self._log_telemetry("MACRO_VETO", {"signal": candidate, "macro_eval": macro_eval})
            return

        live_bin = bool(
            getattr(self.outcome_tracker, "binance_executor", None)
            and getattr(self.outcome_tracker.binance_executor, "live_trading", False)
        )
        # Shadow candidates must be captured before paper-portfolio safety and
        # capacity decisions; those decisions belong to each virtual policy.
        if is_crypto(symbol):
            archived = self._observe(
                "archive_regime_shadow_candidate", candidate, btc_regime, market_breadth, ()
            )
            self._log_telemetry("SHADOW_CANDIDATE_ARCHIVE_RESULT", {
                "symbol": symbol,
                "strategy": strategy,
                "direction": direction,
                "candidate_key_candle": str(candidate.get("candle_time") or candidate.get("datetime") or candidate.get("timestamp") or ""),
                "stored": archived is True,
            })
        rejection = risk_rejection(self.outcome_tracker.closed_trades, self.outcome_tracker.active_trades,
                                   symbol, float(macro_eval["risk_multiplier"]), direction=direction,
                                   live_binance=live_bin)
        if shadow_only:
            self._log_telemetry("SHADOW_CANDIDATE_ONLY", {
                "symbol": symbol,
                "strategy": strategy,
                "direction": direction,
                "reason": (btc_regime or {}).get("reason", "REGIME_BLOCKED"),
                "candidate": candidate,
            })
            return
        if rejection:
            self._log_telemetry("RISK_LIMIT_REJECTED", {"symbol": symbol, "reason": rejection})
            return
        if duplicate_active_symbol:
            logger.info(f"🛡️ Aktif açık işlem var ({symbol}); aday yalnızca gölge defterine kaydedildi.")
            self._log_telemetry("SHADOW_ONLY_DUPLICATE_SYMBOL", {"symbol": symbol})
            return

        logger.info(f"✅ Makro Kapı Onayı Alındı: {symbol} | Risk Çarpanı: {macro_eval['risk_multiplier']}x")

        # 4. Canlı İşlem Takipçisine & Borsaya ÖNCE Kaydet (Borsa reddederse sahte sinyal kartı atılmaz!)
        opened = self.outcome_tracker.register_trade(candidate, macro_eval)
        self._observe("archive_trades", self.outcome_tracker.active_trades)
        if opened is False:
            self._record_signal_in_history(symbol, strategy, direction, candidate)
            self._log_telemetry("BINANCE_ORDER_REJECTED", {"signal": candidate, "macro_eval": macro_eval})
            return

        # 5. Yüksek Görünürlüklü İki Grafik Üretimi (15m Yapısal Görünüm + 1m Mikro İcra)
        candidate_15m = dict(candidate)
        candidate_15m["render_tf"] = "15m (Yapısal Görünüm)"
        chart_15m_path = self.chart_renderer.render_signal_chart(df, candidate_15m, tag="15m")

        df_1m = self.data_provider.fetch_candles(symbol, interval="1m", outputsize=50)
        chart_1m_path = None
        if df_1m is not None and len(df_1m) >= 20:
            candidate_1m = dict(candidate)
            candidate_1m["render_tf"] = "1m (Mikro İcra)"
            chart_1m_path = self.chart_renderer.render_signal_chart(df_1m, candidate_1m, tag="1m")

        # 6. Telegram Bildirimi Gönderimi (15m + 1m Çift Grafik Albümü)
        notified = self.notifier.send_notification(
            candidate, macro_eval, chart_path=chart_15m_path, chart_1m_path=chart_1m_path
        )

        # 7. Geçmişe Kaydetme ve Telemetri
        self._record_signal_in_history(symbol, strategy, direction, candidate)
        self._log_telemetry("SIGNAL_DISPATCHED", {
            "signal": candidate,
            "macro_eval": macro_eval,
            "notified": notified,
            "chart_15m_path": str(chart_15m_path) if chart_15m_path else None,
            "chart_1m_path": str(chart_1m_path) if chart_1m_path else None,
        })

    def _prefetch_symbol_frames(
        self, symbol: str, micro_limit: int, need_higher_tfs: bool
    ) -> Dict[str, Any]:
        bundle: Dict[str, Any] = {}
        try:
            bundle["micro"] = self.data_provider.fetch_candles(symbol, interval="1m", outputsize=micro_limit)
            if need_higher_tfs and bundle["micro"] is not None:
                bundle["df"] = self.data_provider.fetch_candles(symbol, interval=PRIMARY_TIMEFRAME, outputsize=300)
                bundle["hourly"] = self.data_provider.fetch_candles(symbol, interval="1h", outputsize=1000)
        except Exception as exc:
            logger.debug(f"On-cekme atlandi ({symbol}): {exc}")
        return bundle

    def scan_universe(self) -> List[Dict[str, Any]]:
        """Aktif tüm evreni bir kere tarar."""
        self._observe("archive_macro", config.MACRO_GATE_FILE)
        try:
            reconciled = self.outcome_tracker.reconcile_with_binance()
            if reconciled:
                self._log_telemetry("BINANCE_RECONCILE", {"events": reconciled})
            ex = getattr(self.outcome_tracker, "binance_executor", None)
            if ex is not None and hasattr(ex, "consume_ip_recovery") and ex.consume_ip_recovery():
                self._log_telemetry("BINANCE_API_SYNC_RECOVERED", {"brackets_loaded": len(getattr(ex, "leverage_brackets", {}) or {})})
                notifier = getattr(self, "notifier", None)
                if notifier is not None and notifier.is_configured():
                    notifier.send_status_update(
                        status="BİNANCE API SENKRONİZASYONU GERİ GELDİ",
                        details="✅ Binance Futures API erişimi (-2015 sonrası) yeniden sağlandı; kaldıraç limitleri ve pozisyon takibi otomatik senkronize edildi.",
                    )
        except Exception as e:
            logger.error(f"Binance pozisyon esitleme hatasi: {e}")
            self._log_telemetry("BINANCE_RECONCILE_ERROR", {"error": type(e).__name__, "detail": str(e)[:300]})

        ordered_symbols = list(dict.fromkeys(self.symbols + [t["symbol"] for t in self.outcome_tracker.active_trades]))
        excluded_set = {ex.replace("/", "").replace("-", "").upper() for ex in EXCLUDED_SFP_SYMBOLS}
        prefetch_jobs: List[tuple] = []
        for sym in ordered_symbols:
            active = self.outcome_tracker.has_active_trade(sym)
            scanning = is_market_open(sym) and is_session_active_for_scan(sym)
            observing = bool(self._observe("needs_capture", sym))
            if not active and not scanning and not observing:
                continue
            clean_sym = sym.replace("/", "").replace("-", "").upper()
            frozen = bool(scanning and (not active) and self.news_guard.check_freeze(sym).get("is_frozen"))
            need_higher = bool(scanning and (not active) and (clean_sym not in excluded_set) and (not frozen))
            micro_limit = 1000 if (active or observing) else 120
            prefetch_jobs.append((sym, micro_limit, need_higher))

        prefetched_map: Dict[str, Dict[str, Any]] = {}
        if len(prefetch_jobs) > 1 and getattr(self, "data_provider", None) is not None:
            with ThreadPoolExecutor(max_workers=min(12, len(prefetch_jobs))) as pool:
                future_map = {
                    sym: pool.submit(self._prefetch_symbol_frames, sym, mlim, need_hi)
                    for sym, mlim, need_hi in prefetch_jobs
                }
                for sym, fut in future_map.items():
                    try:
                        res_bundle = fut.result()
                        if res_bundle:
                            prefetched_map[sym] = res_bundle
                    except Exception:
                        pass

        btc_regime = None
        btc_htf_trend = None
        market_breadth = None
        if any(is_crypto(sym) for sym in ordered_symbols):
            from . import config as _cfg
            from .execution_policy import altcoin_market_breadth, crypto_regime_status
            need_regime = getattr(_cfg, "ENABLE_MARKET_REGIME_FILTER", True)
            need_btc_trend = getattr(_cfg, "CRYPTO_BLOCK_OPPOSING_BTC_4H", False)
            if (need_regime or need_btc_trend) and getattr(self, "data_provider", None) is not None:
                anchor_sym = getattr(_cfg, "REGIME_ANCHOR_SYMBOL", "BTC/USD")
                anchor_hourly = (prefetched_map.get(anchor_sym) or {}).get("hourly")
                if anchor_hourly is None or (need_btc_trend and len(anchor_hourly) < 800):
                    try:
                        anchor_hourly = self.data_provider.fetch_candles(
                            anchor_sym, interval="1h", outputsize=(900 if need_btc_trend else 200)
                        )
                    except Exception:
                        anchor_hourly = anchor_hourly
                if need_regime:
                    btc_regime = crypto_regime_status(anchor_hourly)
                    self._handle_crypto_regime_transition(btc_regime)
                    if not btc_regime.get("allowed", True):
                        logger.info(
                            f"⏸️ [PİYASA REJİM KORUMASI] Kripto yeni girişler duraklatıldı "
                            f"({btc_regime.get('reason')}: BTC 4H ATR%={btc_regime.get('atr_pct')}%, "
                            f"ER12={btc_regime.get('er12')}). Açık işlemler yönetilmeye devam ediyor."
                        )
                if need_btc_trend and isinstance(anchor_hourly, pd.DataFrame) and not anchor_hourly.empty:
                    try:
                        btc_htf_trend = higher_timeframe_trend(anchor_hourly, datetime.now(timezone.utc))
                    except Exception:
                        btc_htf_trend = None
            hourly_by_symbol = {
                sym: (prefetched_map.get(sym) or {}).get("hourly")
                for sym in ordered_symbols
                if is_crypto(sym)
            }
            market_breadth = altcoin_market_breadth(hourly_by_symbol, datetime.now(timezone.utc))

        findings = []
        for symbol in ordered_symbols:
            try:
                sym_prefetched = prefetched_map.get(symbol)
                if is_crypto(symbol) and (
                    btc_regime is not None or btc_htf_trend is not None or market_breadth is not None
                ):
                    extra = {}
                    if btc_regime is not None:
                        extra["btc_regime"] = btc_regime
                    if btc_htf_trend is not None:
                        extra["btc_htf_trend"] = btc_htf_trend
                    if market_breadth is not None:
                        extra["market_breadth"] = market_breadth
                    sym_prefetched = {**(sym_prefetched or {}), **extra}
                res = self.scan_symbol(symbol, prefetched=sym_prefetched)
                if res:
                    findings.append(res)
            except Exception as e:
                logger.error(f"Sembol tarama hatası ({symbol}): {e}")
                self._log_telemetry("SCAN_ERROR", {"symbol": symbol, "error": type(e).__name__, "detail": str(e)[:300]})
        return findings

    def _handle_crypto_regime_transition(self, btc_regime: Optional[Dict[str, Any]]) -> None:
        """Volatil/testere rejimine giriste ve cikista Telegram durum bildirimi gonderir (spamsiz kalici durum)."""
        if not btc_regime:
            return
        cur_reason = str(btc_regime.get("reason") or "")
        if cur_reason in ("DISABLED", "INSUFFICIENT_DATA", ""):
            return

        cur_allowed = bool(btc_regime.get("allowed", True))
        state_file = config.DATA_DIR / "crypto_regime_state.json"
        prev_state: Dict[str, Any] = {}
        if state_file.exists():
            try:
                prev_state = json.loads(state_file.read_text(encoding="utf-8"))
                if not isinstance(prev_state, dict):
                    prev_state = {}
            except Exception:
                prev_state = {}

        prev_notified = prev_state.get("notified_allowed")
        prev_reason = prev_state.get("notified_reason") or prev_state.get("reason")
        should_notify = (
            (prev_notified is None and not cur_allowed)
            or (prev_notified is True and not cur_allowed)
            or (prev_notified is False and cur_allowed)
        )

        notified_allowed = prev_notified
        notified_reason = prev_state.get("notified_reason")
        if should_notify:
            atr_pct = btc_regime.get("atr_pct")
            er_pct = round(float(btc_regime.get("er12") or 0.0) * 100.0, 1)
            as_of_4h = btc_regime.get("as_of_4h") or "-"

            if not cur_allowed:
                if cur_reason == "EXTREME_VOLATILITY":
                    status_title = "REJİM KORUMASI AKTİF (AŞIRI VOLATİLİTE)"
                    reason_label = f"Aşırı Volatilite Şoku (BTC 4H ATR% = %{atr_pct} | Eşik: &gt;= %{config.REGIME_EXTREME_ATR_PCT})"
                else:
                    status_title = "REJİM KORUMASI AKTİF (TESTERE PİYASASI)"
                    reason_label = f"Yönsüz Yüksek Volatilite Testeresi (ATR% = %{atr_pct}, ER12 = %{er_pct})"
                details = (
                    f"⏸️ <b>Yeni kripto işlem girişleri duraklatıldı.</b>\n"
                    f"• <b>Sebep:</b> {reason_label}\n"
                    f"• <b>BTC 4H ER12:</b> %{er_pct} | <b>Son 4H Mum:</b> <code>{as_of_4h}</code>\n"
                    f"• Açık işlemler yönetilmeye devam eder; piyasa normale dönünce otomatik bildirim gelecektir."
                )
            else:
                status_title = "VOLATİL REJİM BİTTİ — TARAMA AKTİF"
                details = (
                    f"🟢 <b>Kripto piyasası normal koşullara döndü, yeni girişler yeniden aktif.</b>\n"
                    f"• <b>BTC 4H ATR%:</b> %{atr_pct} | <b>ER12:</b> %{er_pct}\n"
                    f"• <b>Çıkılan Rejim:</b> <code>{prev_reason or 'VOLATILE'}</code> (Son 4H: <code>{as_of_4h}</code>)"
                )

            if hasattr(self, "_log_telemetry"):
                self._log_telemetry("REGIME_TRANSITION", {
                    "from_allowed": prev_notified,
                    "to_allowed": cur_allowed,
                    "reason": cur_reason,
                    "atr_pct": atr_pct,
                    "er12": btc_regime.get("er12"),
                })

            notifier = getattr(self, "notifier", None)
            sent = True
            if notifier is not None and notifier.is_configured():
                try:
                    sent = bool(notifier.send_status_update(status=status_title, details=details))
                except Exception as e:
                    logger.warning(f"Rejim bildirim gönderim hatası: {e}")
                    sent = False
            if sent:
                notified_allowed = cur_allowed
                notified_reason = cur_reason
        elif prev_notified is None and cur_allowed:
            notified_allowed = True
            notified_reason = cur_reason

        payload = {
            "allowed": cur_allowed,
            "reason": cur_reason,
            "atr_pct": btc_regime.get("atr_pct"),
            "er12": btc_regime.get("er12"),
            "as_of_4h": btc_regime.get("as_of_4h"),
            "notified_allowed": notified_allowed,
            "notified_reason": notified_reason,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        try:
            state_file.parent.mkdir(parents=True, exist_ok=True)
            tmp_file = state_file.with_suffix(".tmp")
            tmp_file.write_text(json.dumps(payload, indent=2), encoding="utf-8")
            tmp_file.replace(state_file)
        except Exception as e:
            logger.debug(f"Rejim durum dosyası kaydedilemedi: {e}")

    def run_loop(self):
        """Otonom sürekli çalışma döngüsü."""
        logger.info("=" * 65)
        logger.info("🌺 BEGONYA 00: KURUMSAL SFP (PDH/PDL) & ORB + NEWS GUARD AKTİF")
        logger.info(f"Takip Edilen Semboller: {len(self.symbols)} adet | Zaman Dilimi: {PRIMARY_TIMEFRAME}")
        logger.info(f"Tarama Aralığı: {SCAN_INTERVAL_SECONDS} sn | 0 API Maliyeti Modu")
        logger.info("=" * 65)

        self._log_telemetry("EXECUTION_POLICY_ACTIVE", {
            "version": config.EXECUTION_POLICY_VERSION, "pid": os.getpid(),
            "daily_risk_brakes_enabled": config.ENABLE_DAILY_RISK_BRAKES,
            "daily_loss_limit_r": config.MAX_DAILY_LOSS_R,
            "consecutive_stop_limit": config.MAX_CONSECUTIVE_STOPS,
            "open_risk_limit_r": config.MAX_OPEN_RISK_R,
            "currency_risk_limit_r": config.MAX_CURRENCY_RISK_R,
            "tracking_timeframe": "1m_closed", "htf": "4h_closed_ema50_200",
            "passive_observer_enabled": getattr(self, "diagnostics", None) is not None,
        })
        # 1. Telegram ONLINE Bildirimi Gönder
        try:
            self.notifier.send_status_update(
                status="ONLINE",
                details="🟢 <b>Begonya 00 Canlı Tarama Motoru Aktif Edildi.</b>\n"
                        f"🎯 <b>Evren:</b> <code>{len(self.symbols)} Enstrüman</code> ({PRIMARY_TIMEFRAME})\n"
                        "⚡ <b>Model:</b> Klasik SFP + Hacim Anomalisi & Seans ORB\n"
                        "🌊 <b>Likidite:</b> Tüm Swing High/Low, PDH/PDL ve Asya Uçları Aktif."
            )
        except Exception as e:
            logger.warning(f"Telegram ONLINE bildirimi hatası: {e}")

        try:
            RUNTIME_LOCK_FILE.write_text(json.dumps({"pid": os.getpid(), "started_at": datetime.now().isoformat()}), encoding="utf-8")
        except Exception:
            pass

        def sig_handler(signum, frame):
            logger.info("🛑 Durdurma sinyali alındı...")
            self._is_running = False

        signal.signal(signal.SIGINT, sig_handler)
        signal.signal(signal.SIGTERM, sig_handler)

        try:
            while self._is_running:
                start_t = time.time()
                try:
                    findings = self.scan_universe()
                    perf = self.outcome_tracker.get_performance_stats()
                    if perf["total_trades"] > 0:
                        logger.info(f"📊 Performans Durumu: {perf['total_trades']} İşlem | Win-Rate: %{perf['win_rate']} | Net R: {perf['total_r']}R")
                except Exception as e:
                    logger.error(f"Döngü hatası: {e}")

                elapsed = time.time() - start_t
                self._log_telemetry("SCAN_CYCLE_COMPLETED", {"pid": os.getpid(), "elapsed_seconds": round(elapsed, 2), "symbols": len(self.symbols)})
                sleep_time = max(1.0, SCAN_INTERVAL_SECONDS - elapsed)
                time.sleep(sleep_time)
        finally:
            try:
                RUNTIME_LOCK_FILE.unlink(missing_ok=True)
            except Exception:
                pass
            logger.info("Begonya 00 motoru güvenle sonlandırıldı.")
            # 2. Telegram OFFLINE Bildirimi Gönder
            try:
                self.notifier.send_status_update(
                    status="OFFLINE",
                    details="🔴 <b>Begonya 00 Canlı Motoru Kapatıldı / Çevrimdışı.</b>\n"
                            "⚠️ Otonom tarama ve canlı işlem takibi durduruldu."
                )
            except Exception as e:
                logger.warning(f"Telegram OFFLINE bildirimi hatası: {e}")
