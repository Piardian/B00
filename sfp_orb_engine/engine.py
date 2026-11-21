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
        self.outcome_tracker = OutcomeTracker(notifier=self.notifier)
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
        if config.REQUIRE_PRO_TREND_AAA and htf_trend not in {"BULLISH", "BEARISH"}:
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
            pool_lbl = sfp_res.get("pool_label", "Swing")
            logger.info(f"🎯 SFP Tespit Edildi: {symbol} -> {sfp_res['direction']} [{sfp_res['grade']} | {pool_lbl}]")
            self._process_candidate(df, sfp_res)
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
                expected = "BULLISH" if orb_res["direction"] == "LONG" else "BEARISH"
                if htf_trend == expected:
                    orb_res["grade"] = "AAA (HTF ORB)"
                    orb_res["trend_alignment"] = "PRO_TREND"
                logger.info(f"⚡ ORB Kırılımı Tespit Edildi: {symbol} -> {orb_res['direction']} [{orb_res['grade']}]")
                self._process_candidate(df, orb_res)
                return orb_res

        self._log_telemetry("NO_SETUP", {"symbol": symbol, "last_bar": str(df.iloc[-1].datetime), "htf_trend": htf_trend})
        return None

    def _process_candidate(self, df, candidate: Dict[str, Any]):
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
        if self.outcome_tracker.has_active_trade(symbol):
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
        rejection = risk_rejection(self.outcome_tracker.closed_trades, self.outcome_tracker.active_trades,
                                   symbol, float(macro_eval["risk_multiplier"]), direction=direction,
                                   live_binance=live_bin)
        if rejection:
            self._log_telemetry("RISK_LIMIT_REJECTED", {"symbol": symbol, "reason": rejection})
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

        findings = []
        for symbol in ordered_symbols:
            try:
                res = self.scan_symbol(symbol, prefetched=prefetched_map.get(symbol))
                if res:
                    findings.append(res)
            except Exception as e:
                logger.error(f"Sembol tarama hatası ({symbol}): {e}")
                self._log_telemetry("SCAN_ERROR", {"symbol": symbol, "error": type(e).__name__, "detail": str(e)[:300]})
        return findings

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
