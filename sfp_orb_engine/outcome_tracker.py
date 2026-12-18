"""
🌺 Begonya 00 - Otonom Islem Yasam Dongusu ve Sonuc Takipcesi (Outcome Tracker / Paper Ledger)
Sinyallerin TP1, TP2, Break-Even ve SL durumlarini canli takip eder ve Telegram'a guncelleme atar.
"""

import json
import time
import logging
from typing import Dict, Any, List, Optional
from datetime import datetime, timezone, timedelta
from pathlib import Path

from .config import (
    DATA_DIR,
    NOTIFY_TRADE_LIFECYCLE,
    TP1_CLOSE_RATIO,
    TP2_CLOSE_RATIO,
    TP2_RUNNER_RATIO,
    TRAILING_LOCK_BUFFER_R,
    TRAILING_MIN_LOCK_R,
    TRAILING_MIN_STEP_R,
    is_market_open,
    round_price,
    is_crypto,
)
from .telegram_notifier import TelegramNotifier
from . import config
from .execution_policy import utc_time, risk_rejection, NO_FILL_REASONS, TRT
from .entry_mechanics import is_slice_through_candle, evaluate_entry_candle_reaction
from .liquidity_pools import latest_confirmed_15m_swing_sl

logger = logging.getLogger("Begonya00.OutcomeTracker")

ACTIVE_TRADES_FILE = DATA_DIR / "active_trades.json"
CLOSED_LEDGER_FILE = DATA_DIR / "trade_ledger.json"


def get_friction_config(symbol: str) -> Dict[str, float]:
    """
    Enstrümana göre piyasa sürtünme (Friction) katsayılarını döndürür:
    - spread_ratio: Fiyatın TP seviyesini aşması gereken asgari marj (oran olarak)
    - fee_r: İşlem başına komisyon + ortalama slipaj maliyeti (R cinsinden)
    """
    clean = symbol.replace("/", "").replace("-", "").upper()
    if is_crypto(symbol) or is_crypto(clean):
        return {"spread_ratio": 0.0004, "fee_r": 0.08}
    if "XAU" in clean or "GOLD" in clean:
        return {"spread_ratio": 0.0003, "fee_r": 0.08}
    return {"spread_ratio": 0.0002, "fee_r": 0.08}


class OutcomeTracker:
    def __init__(self, notifier: Optional[TelegramNotifier] = None, enable_binance_executor: bool = False):
        self.notifier = notifier or TelegramNotifier()
        self.storage_corrupt: bool = False
        self.active_trades = self._load_json(ACTIVE_TRADES_FILE)
        self.closed_trades = self._load_json(CLOSED_LEDGER_FILE)
        if enable_binance_executor:
            try:
                from .binance_executor import BinanceExecutor
                self.binance_executor = BinanceExecutor()
            except Exception as e:
                logger.warning(f"BinanceExecutor baslatilamadi: {e}")
                self.binance_executor = None
        else:
            self.binance_executor = None

    def has_active_trade(self, symbol: str) -> bool:
        """Belirtilen sembol icin su an aktif (PENDING_LIMIT, OPEN, TP1_HIT, TRAILING_ACTIVE veya acik borsa durumu) pozisyon var mi?"""
        return any(
            t.get("symbol") == symbol
            and t.get("status") in ["PENDING_LIMIT", "OPEN", "TP1_HIT", "TRAILING_ACTIVE", "CLOSE_PENDING", "EXIT_UNCONFIRMED", "ORPHAN_MANAGED"]
            for t in self.active_trades
        )

    def _load_json(self, path: Path) -> List[Dict[str, Any]]:
        if path.exists():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(data, list):
                    raise ValueError(f"{path.name} liste degil")
                return data
            except Exception as exc:
                self.storage_corrupt = True
                import shutil
                backup = path.with_suffix(f".corrupt.{int(time.time())}.json")
                try:
                    shutil.copy2(path, backup)
                except Exception:
                    pass
                logger.critical(f"🚨 [KRİTİK] {path} okunamadı ({exc}); yedek={backup}")
        return []

    def _save_json(self, path: Path, data: Any):
        if getattr(self, "storage_corrupt", False) and not data and path.exists():
            logger.critical(f"🚨 Bozuk {path.name} üzerine boş liste yazılması engellendi.")
            return
        try:
            import os
            import time
            tmp_path = path.with_suffix(".tmp")
            tmp_path.write_text(json.dumps(data, indent=2, default=str), encoding="utf-8")
            for attempt in range(5):
                try:
                    os.replace(tmp_path, path)
                    return
                except PermissionError:
                    time.sleep(0.05)
            path.write_text(json.dumps(data, indent=2, default=str), encoding="utf-8")
        except Exception as e:
            logger.warning(f"Dosya kaydedilemedi ({path}): {e}")

    def register_trade(self, signal: Dict[str, Any], macro_eval=None):
        """Yeni acilan sinyali canli takip listesine ekler."""
        symbol = signal.get("symbol")
        strategy = signal.get("strategy")
        direction = signal.get("direction")
        entry = float(signal.get("entry", 0.0))
        sl = float(signal.get("stop_loss", 0.0))
        tp1 = float(signal.get("tp1", 0.0))
        tp2 = float(signal.get("tp2", 0.0))
        risk_pips = float(signal.get("risk_pips", 0.0))
        rr = float(signal.get("rr_ratio", 2.5))
        entry_candle_time = str(signal.get("datetime") or signal.get("candle_time") or "")

        base_id = f"{symbol.replace('/', '')}_{int(time.time())}"
        existing_ids = {t.get("id") for t in self.active_trades} | {t.get("id") for t in self.closed_trades}
        trade_id = base_id
        if trade_id in existing_ids:
            seq = 2
            while f"{base_id}_{seq}" in existing_ids:
                seq += 1
            trade_id = f"{base_id}_{seq}"

        trade = {
            "id": trade_id,
            "symbol": symbol,
            "strategy": strategy,
            "direction": direction,
            "grade": signal.get("grade", "A"),
            "entry": entry,
            "original_sl": sl,
            "current_sl": sl,
            "tp1": tp1,
            "tp2": tp2,
            "tp1_r": abs(tp1-entry)/abs(entry-sl),
            "risk_pips": abs(entry - sl),
            "risk_multiplier": 1.0 if is_crypto(symbol) else float((macro_eval or {}).get("risk_multiplier", 1.0)),
            "gate_bias": (macro_eval or {}).get("gate_bias"),
            "policy_version": config.EXECUTION_POLICY_VERSION,
            "zone_low": float(signal.get("zone_low", min(entry, sl))),
            "zone_high": float(signal.get("zone_high", max(entry, sl))),
            "rr_ratio": abs(tp2-entry)/abs(entry-sl),
            "tp2_source": signal.get("tp2_source"),
            "tp2_pool_type": signal.get("tp2_pool_type"),
            "tp2_pool_price": signal.get("tp2_pool_price"),
            "tp2_note": signal.get("tp2_note"),
            "tp2_timeframe": signal.get("tp2_timeframe", "15m"),
            "trailing_mode": "POST_TP2_RUNNER",
            "tp2_partial_hit": False,
            "is_limit": signal.get("is_limit", True),
            "status": "PENDING_LIMIT",  # "PENDING_LIMIT", "OPEN", "TP1_HIT", "TRAILING_ACTIVE", "CLOSED"
            "entry_candle_time": entry_candle_time,
            "opened_at": datetime.now(timezone.utc).isoformat(),
            "last_checked_at": datetime.now().isoformat(),
        }

        self.active_trades.append(trade)
        if signal.get('entry_deadline_utc'):
            trade['entry_deadline_utc'] = utc_time(signal['entry_deadline_utc']).isoformat()
        self._save_json(ACTIVE_TRADES_FILE, self.active_trades)
        logger.info(f"📝 Yeni emir limit takibe alindi (Retest Bekleniyor): {trade_id} ({symbol} {direction} @ {entry})")
        if self.binance_executor and is_crypto(symbol):
            live_crypto = bool(
                getattr(self.binance_executor, "live_trading", False)
                and self.binance_executor.is_configured()
            )
            try:
                res = self.binance_executor.execute_signal(signal, macro_eval)
                if res and isinstance(res, dict):
                    status_code = res.get("status")
                    if status_code == "LIVE_SUBMITTED" and "order" in res:
                        trade["binance_executed"] = True
                        actual_sl = res["order"].get("sl_price")
                        actual_entry = res["order"].get("entry_price")
                        actual_qty = res["order"].get("quantity")
                        actual_tp1 = res["order"].get("tp1_price")
                        actual_tp2 = res["order"].get("tp2_price")
                        mapping = self.binance_executor.map_symbol(symbol)
                        scale = mapping[1] if mapping else 1.0
                        if actual_sl:
                            trade["original_sl"] = float(actual_sl) / scale
                            trade["current_sl"] = float(actual_sl) / scale
                        if actual_entry:
                            trade["entry"] = float(actual_entry) / scale
                        if actual_tp1:
                            trade["tp1"] = float(actual_tp1) / scale
                        if actual_tp2:
                            trade["tp2"] = float(actual_tp2) / scale
                        if actual_qty:
                            trade["initial_quantity"] = float(actual_qty)
                            trade["quantity"] = float(actual_qty)
                            trade["planned_quantity"] = float(actual_qty)
                            trade["filled_quantity"] = float(actual_qty)
                        if not trade.get("is_limit", True):
                            trade["status"] = "OPEN"
                            trade["filled_at"] = datetime.now(timezone.utc).isoformat()
                            trade["fill_model"] = "MARKET_FILLED"
                            if res.get("tp1_confirmed") is False:
                                trade["tp1_update_pending"] = True
                        actual_risk = abs(float(trade["entry"]) - float(trade["original_sl"]))
                        if actual_risk > 0:
                            trade["risk_pips"] = actual_risk
                            trade["tp1_r"] = abs(float(trade["tp1"]) - float(trade["entry"])) / actual_risk
                            trade["rr_ratio"] = abs(float(trade["tp2"]) - float(trade["entry"])) / actual_risk
                        self._save_json(ACTIVE_TRADES_FILE, self.active_trades)
                        return True
                    elif status_code == "UNPROTECTED_OPEN":
                        # Giriş doldu veya durumu belirsiz ama pozisyon borsada açık kalmış olabilir -> Takipten ASLA çıkarma!
                        trade["binance_executed"] = True
                        trade["status"] = "OPEN"
                        trade["sl_repair_pending"] = True
                        trade["filled_at"] = datetime.now(timezone.utc).isoformat()
                        fq = float(res.get("filled_qty") or (res.get("order") or {}).get("quantity") or 0.0)
                        if fq > 0:
                            trade["initial_quantity"] = fq
                            trade["quantity"] = fq
                            trade["planned_quantity"] = fq
                        self._save_json(ACTIVE_TRADES_FILE, self.active_trades)
                        logger.critical(f"🚨 [KORUMASIZ/BELİRSİZ POZİSYON TAKİBE ALINDI] {trade['id']} ({symbol}): {res.get('error')}")
                        return True
                    elif status_code in ("REJECTED_SIZING", "ENTRY_FAILED", "EXCEPTION"):
                        reject_msg = str(res.get("reason") or res.get("error") or status_code)
                        trade["binance_executed"] = False
                        trade["binance_reject_reason"] = reject_msg
                        if live_crypto:
                            self.active_trades = [t for t in self.active_trades if t is not trade]
                            trade.update(
                                status="CLOSED",
                                close_reason="BINANCE_REJECTED",
                                r_result=0.0,
                                gross_r=0.0,
                                net_r=0.0,
                                fee_r=0.0,
                                weighted_net_r=0.0,
                                closed_at=datetime.now(timezone.utc).isoformat(),
                            )
                            self.closed_trades.append(trade)
                            self._save_json(ACTIVE_TRADES_FILE, self.active_trades)
                            self._save_json(CLOSED_LEDGER_FILE, self.closed_trades)
                            logger.warning(f"🚫 Binance reddi nedeniyle canlı işlem aktif/paper deftere alınmadı ({symbol}): {reject_msg}")
                            return False
                self._save_json(ACTIVE_TRADES_FILE, self.active_trades)
            except Exception as e:
                trade["binance_executed"] = False
                trade["binance_reject_reason"] = str(e)
                logger.error(f"Binance emir iletim hatasi ({symbol}): {e}")
                if live_crypto:
                    self.active_trades = [t for t in self.active_trades if t is not trade]
                    trade.update(
                        status="CLOSED",
                        close_reason="BINANCE_REJECTED",
                        r_result=0.0,
                        gross_r=0.0,
                        net_r=0.0,
                        fee_r=0.0,
                        weighted_net_r=0.0,
                        closed_at=datetime.now(timezone.utc).isoformat(),
                    )
                    self.closed_trades.append(trade)
                    self._save_json(ACTIVE_TRADES_FILE, self.active_trades)
                    self._save_json(CLOSED_LEDGER_FILE, self.closed_trades)
                    return False
                self._save_json(ACTIVE_TRADES_FILE, self.active_trades)
        return True

    @staticmethod
    def _position_split_shares(
        trade: Dict[str, Any],
        tp2_val: float,
        entry: float,
        risk: float,
        long: bool,
    ):
        """Returns `(tp1_share, tp2_share, runner_share, tp2_realized_r)` for partial exit R math."""
        tp1_share = float(trade.get("tp1_realized_share") or TP1_CLOSE_RATIO)
        if trade.get("tp2_partial_hit"):
            if trade.get("tp2_partial_mode") is False:
                tp2_share = float(trade.get("tp2_realized_share") or 0.0)
            else:
                tp2_share = float(trade.get("tp2_realized_share") or TP2_CLOSE_RATIO)
            runner_share = max(0.0, 1.0 - tp1_share - tp2_share)
            tp2_real_r = float(
                trade.get("tp2_realized_r")
                if trade.get("tp2_realized_r") is not None
                else ((tp2_val - entry) if long else (entry - tp2_val)) / risk
            )
            return tp1_share, tp2_share, runner_share, tp2_real_r
        runner_share = max(0.0, 1.0 - tp1_share)
        tp2_real_r = ((tp2_val - entry) if long else (entry - tp2_val)) / risk
        return tp1_share, 0.0, runner_share, tp2_real_r

    @staticmethod
    def _compute_hybrid_trailing_sl(
        trade: Dict[str, Any],
        peak_price: float,
        current_close: float,
        df_15m: Optional[Any] = None,
    ) -> float:
        """
        TP2 (Likidite Havuzu) alındıktan sonra devreye giren Hibrit Trailing Stop:
        1. Asgari kâr kilidi: +1.0R (`TRAILING_MIN_LOCK_R`)
        2. Kâr koruma tamponu: peak_R - 0.75R (`TRAILING_LOCK_BUFFER_R`)
        3. Yapısal 15m swing SL: son teyitli 15m swing low/high (+1.0R üstü, güvenli tamponlu)
        Yalnızca kar lehine tek yönlü daralır ve mevcut kapanışın arkasına kelepçelenir.
        """
        entry = float(trade["entry"])
        risk = max(abs(entry - float(trade["original_sl"])), 1e-12)
        long = trade["direction"] == "LONG"
        sign = 1.0 if long else -1.0

        prev_peak = float(trade.get("peak_price") or entry)
        new_peak = max(prev_peak, peak_price) if long else min(prev_peak, peak_price)
        trade["peak_price"] = new_peak
        peak_r = max(0.0, ((new_peak - entry) if long else (entry - new_peak)) / risk)
        trade["peak_r"] = round(peak_r, 4)

        lock_r = max(TRAILING_MIN_LOCK_R, peak_r - TRAILING_LOCK_BUFFER_R)
        sl_lock = entry + sign * lock_r * risk

        atr_15m = 0.0
        if df_15m is not None and len(df_15m) >= 5:
            try:
                highs = df_15m["high"].astype(float)
                lows = df_15m["low"].astype(float)
                closes = df_15m["close"].astype(float)
                tr = (highs - lows).abs()
                if len(closes) > 1:
                    prev_c = closes.shift(1)
                    tr = tr.combine((highs - prev_c).abs(), max).combine((lows - prev_c).abs(), max)
                atr_val = float(tr.tail(14).mean())
                if atr_val > 0 and atr_val == atr_val:
                    atr_15m = atr_val
            except Exception:
                atr_15m = 0.0

        sl_struct = latest_confirmed_15m_swing_sl(
            df_15m=df_15m,
            direction=trade["direction"],
            entry=entry,
            risk=risk,
            current_close=current_close,
            atr_15m=atr_15m,
        )

        curr_sl = float(trade.get("current_sl") or trade.get("original_sl") or entry)
        candidates = [curr_sl, sl_lock]
        if sl_struct is not None:
            candidates.append(float(sl_struct))

        raw_best = max(candidates) if long else min(candidates)
        safety_buf = max(0.05 * risk, entry * 0.0005)
        if current_close > 0:
            if long and raw_best >= current_close - safety_buf:
                clamped = current_close - safety_buf
                raw_best = max(curr_sl, clamped)
            elif (not long) and raw_best <= current_close + safety_buf:
                clamped = current_close + safety_buf
                raw_best = min(curr_sl, clamped)

        return max(curr_sl, raw_best) if long else min(curr_sl, raw_best)

    def _apply_trailing_update(
        self,
        trade: Dict[str, Any],
        new_sl: float,
        initial_activation: bool = False,
        event_time: Optional[datetime] = None,
        note_prefix: str = "",
    ) -> bool:
        """
        Trailing Stop seviyesini günceller; yalnızca TP2 sonrası ilk aktivasyonda
        veya `>= TRAILING_MIN_STEP_R` iyileşmede canlı Binance/Telegram'a yansıtır.
        """
        entry = float(trade["entry"])
        risk = max(abs(entry - float(trade["original_sl"])), 1e-12)
        long = trade["direction"] == "LONG"
        curr_sl = float(trade.get("current_sl") or trade.get("original_sl") or entry)

        improved_r = ((new_sl - curr_sl) if long else (curr_sl - new_sl)) / risk
        lock_r = ((new_sl - entry) if long else (entry - new_sl)) / risk

        if not initial_activation and improved_r < TRAILING_MIN_STEP_R:
            return False

        prev_status = trade.get("status")
        if initial_activation:
            trade["status"] = "TRAILING_ACTIVE"
            trade["trailing_mode"] = "POST_TP2_RUNNER"
            if event_time is not None and not trade.get("tp2_hit_at"):
                trade["tp2_hit_at"] = event_time.isoformat()

        is_live = (
            is_crypto(trade.get("symbol", ""))
            and trade.get("binance_executed") is True
            and self.binance_executor is not None
        )
        if is_live and improved_r > 1e-6:
            target_trade = {
                **trade,
                "current_sl": new_sl,
                "status": "TRAILING_ACTIVE",
                "trailing_r": round(lock_r, 2),
                "trailing_mode": "POST_TP2_RUNNER",
            }
            sync_ok = self.binance_executor.sync_outcome_event("EVENT_TRAILING_SL", target_trade)
            if sync_ok is False:
                logger.warning(f"⚠️ {trade.get('symbol')} Trailing SL Binance üzerinde güncellenemedi; mevcut SL korunuyor.")
                if initial_activation:
                    trade["status"] = "TRAILING_ACTIVE"
                    trade["trailing_sl_pending"] = True
                return False

        trade.update(
            status="TRAILING_ACTIVE",
            current_sl=new_sl,
            trailing_r=round(lock_r, 2),
            trailing_mode="POST_TP2_RUNNER",
        )
        trade.pop("trailing_sl_pending", None)
        if prev_status != "TRAILING_ACTIVE" or improved_r >= TRAILING_MIN_STEP_R:
            msg = (
                f"{note_prefix}Likidite havuzu (TP2) sonrası İz Süren Stop +{lock_r:.2f}R "
                f"({new_sl:.6g}) seviyesine kilitlendi."
            )
            self._notify_lifecycle(trade, "TRAILING_SL", msg)
            if (not is_live) and self.binance_executor is not None and improved_r > 1e-6:
                self.binance_executor.sync_outcome_event("EVENT_TRAILING_SL", trade)
        return True

    def _maybe_apply_mid_profit_lock(
        self,
        trade: Dict[str, Any],
        favorable_extreme: float,
        event_time: Optional[datetime] = None,
    ) -> bool:
        """
        TP1 sonrasi TP2 beklenirken fiyat +MID_PROFIT_LOCK_TRIGGER_R (+2.0R) seviyesine
        ulasirsa SL'yi BE (0R) yerine +MID_PROFIT_LOCK_SL_R (+0.75R) seviyesine tasir.
        TP2 emrini bozmaz ve status'u TP1_HIT olarak korur.
        """
        trigger_r = float(getattr(config, "MID_PROFIT_LOCK_TRIGGER_R", 2.0))
        lock_r = float(getattr(config, "MID_PROFIT_LOCK_SL_R", 0.75))
        if trigger_r <= 1.0 or lock_r <= 0.0:
            return False
        if trade.get("status") != "TP1_HIT" or trade.get("tp2_partial_hit") or trade.get("mid_profit_locked"):
            return False

        entry = float(trade["entry"])
        risk = max(abs(entry - float(trade["original_sl"])), 1e-12)
        long = trade["direction"] == "LONG"
        tp2_val = float(trade.get("tp2") or 0.0)
        tp2_r = ((tp2_val - entry) if long else (entry - tp2_val)) / risk if tp2_val > 0 else 0.0
        if tp2_r <= trigger_r + 0.15:
            return False

        reached_r = ((float(favorable_extreme) - entry) if long else (entry - float(favorable_extreme))) / risk
        prev_mfe = float(trade.get("max_favorable_r") or 0.0)
        if reached_r > prev_mfe:
            trade["max_favorable_r"] = round(reached_r, 3)
        if max(reached_r, prev_mfe) + 1e-9 < trigger_r:
            return False

        new_sl = round_price((entry + lock_r * risk) if long else (entry - lock_r * risk))
        curr_sl = float(trade.get("current_sl") or trade.get("original_sl") or entry)
        if (new_sl <= curr_sl) if long else (new_sl >= curr_sl):
            return False

        is_live = (
            is_crypto(trade.get("symbol", ""))
            and trade.get("binance_executed") is True
            and self.binance_executor is not None
        )
        if is_live:
            sync_ok = self.binance_executor.sync_outcome_event("EVENT_TRAILING_SL", {**trade, "current_sl": new_sl})
            if sync_ok is False:
                logger.warning(f"⚠️ {trade.get('symbol')} ara kar kilidi (+{lock_r:.2f}R) Binance'a iletilemedi; BE korunuyor.")
                return False

        trade.update(
            current_sl=new_sl,
            mid_profit_locked=True,
            mid_profit_lock_r=round(lock_r, 2),
            mid_profit_locked_at=(event_time or datetime.now(timezone.utc)).isoformat(),
        )
        self._notify_lifecycle(
            trade,
            "MID_PROFIT_LOCK",
            f"+{trigger_r:.1f}R aşıldı; TP2 beklenirken stop girişten +{lock_r:.2f}R ({new_sl:.6g}) kâr kilidine taşındı.",
        )
        if (not is_live) and self.binance_executor is not None:
            self.binance_executor.sync_outcome_event("EVENT_TRAILING_SL", trade)
        return True

    def check_trade_progress(self, symbol: str, current_bar: Dict[str, Any], df_15m: Optional[Any] = None):
        """Consume each completed UTC 1m bar once. Ambiguous OHLC exits use stop first.

        A penetrated resting limit is filled before reaction is evaluated.
        On its fill bar, stop has priority and targets are not credited. Failed
        reaction without a stop exits at close rather than erasing the fill.
        """
        bar_time = utc_time(current_bar["datetime"])
        event_time = bar_time + timedelta(minutes=1)
        if event_time > datetime.now(timezone.utc):
            return
        high, low, close, open_p = (float(current_bar[k]) for k in ("high", "low", "close", "open"))
        remaining = []
        for trade in self.active_trades:
            if trade["symbol"] != symbol:
                remaining.append(trade)
                continue
            opened = utc_time(trade["opened_at"], legacy_local=True)
            last = trade.get("last_processed_bar")
            if bar_time < opened or (last and bar_time <= utc_time(last)):
                remaining.append(trade)
                continue
            # Require an uninterrupted history, allowing only known market closure.
            expected = utc_time(last) + timedelta(minutes=1) if last else opened.replace(second=0, microsecond=0) + timedelta(minutes=1)
            if not last and opened.second == 0 and opened.microsecond == 0:
                expected = opened
            while expected < bar_time and not is_market_open(symbol, expected):
                expected += timedelta(minutes=1)
            if expected < bar_time:
                is_live_bin = bool(is_crypto(symbol) and trade.get("binance_executed") is True)
                gap_age_min = (bar_time - expected).total_seconds() / 60.0
                # 1m engine replay fetches only ~1000 bars (~16.6h); a multi-hour
                # shadow gap past backfill horizon cannot recover and must not brick new signals.
                if not is_live_bin and gap_age_min > 720.0:
                    logger.warning(
                        "Shadow tracking gap expired for %s (%s -> %s, %.1f min); closing cleanly",
                        trade["id"], expected, bar_time, gap_age_min,
                    )
                    trade["tracking_gap_at"] = expected.isoformat()
                    self._close_trade(trade, "EXIT_UNKNOWN_UNVERIFIED", 0.0, event_time)
                    continue
                trade["tracking_gap_at"] = expected.isoformat()
                logger.warning("Missing 1m history for %s at %s; awaiting backfill", trade["id"], expected)
                remaining.append(trade)
                continue
            trade.pop("tracking_gap_at", None)
            trade["last_processed_bar"] = bar_time.isoformat()
            trade["last_checked_at"] = event_time.isoformat()
            long = trade["direction"] == "LONG"
            entry, sl = trade["entry"], trade["current_sl"]
            risk = abs(entry - trade["original_sl"])
            spread = entry * get_friction_config(symbol)["spread_ratio"]
            status = trade["status"]
            reason = None
            gross = 0.0
            if status == "PENDING_LIMIT":
                others = [t for t in self.active_trades if t is not trade]
                live_bin = bool(self.binance_executor and getattr(self.binance_executor, "live_trading", False))
                rejection = risk_rejection(self.closed_trades, others, symbol,
                    float(trade.get("risk_multiplier", 1.0)), event_time, direction=trade.get("direction"),
                    live_binance=live_bin)
                live_limit_crypto = (
                    is_crypto(symbol)
                    and trade.get("binance_executed") is True
                    and bool(trade.get("is_limit", True))
                )
                touched = False if live_limit_crypto else (
                    True if not trade.get("is_limit", True) else (low <= entry - spread if long else high >= entry + spread)
                )
                expired = event_time >= opened + timedelta(minutes=15 * config.LIMIT_EXPIRY_BARS)
                deadline = trade.get('entry_deadline_utc')
                session_expired = bool(deadline and event_time >= utc_time(deadline))
                if session_expired:
                    expired = True
                    trade['timeout_reason'] = 'SESSION_ENTRY_CUTOFF'
                if (rejection or expired) and live_limit_crypto and self.binance_executor:
                    mapping = self.binance_executor.map_symbol(symbol)
                    live_amt = self.binance_executor.get_open_position_amt(mapping[0]) if mapping else None
                    if live_amt is None or live_amt > 1e-8:
                        # Borsa limit emri aslında dolduysa (veya API okunamadıysa) yanlışlıkla TIMEOUT/CANCEL kapama!
                        remaining.append(trade)
                        continue
                if rejection:
                    reason = "RISK_LIMIT_CANCELLED"
                    trade["risk_rejection"] = rejection
                elif expired:
                    reason = "TIMEOUT_NO_FILL"
                elif touched:
                    # A resting limit cannot be cancelled retroactively after
                    # observing the fill candle's close. Record its penetration
                    # before evaluating stop/reaction. Targets in this candle
                    # remain uncredited because OHLC cannot establish ordering.
                    trade["status"] = "OPEN"
                    trade["filled_at"] = event_time.isoformat()
                    trade["fill_bar_started_at"] = bar_time.isoformat()
                    trade["fill_time_precision"] = "ONE_MINUTE_BAR"
                    trade["fill_model"] = "MARKET_CLOSE" if not trade.get("is_limit", True) else "PASSIVE_LIMIT_PENETRATION_OHLC_CONSERVATIVE"
                    zone_low = trade.get("zone_low", min(entry, sl))
                    zone_high = trade.get("zone_high", max(entry, sl))
                    stop_touched = low <= sl if long else high >= sl
                    invalid = config.REQUIRE_ENTRY_REACTION and (
                        stop_touched or is_slice_through_candle(trade["direction"], open_p, high, low, close, zone_low, zone_high)
                        or not evaluate_entry_candle_reaction(trade["direction"], open_p, high, low, close, zone_low, zone_high))
                    if stop_touched:
                        reason, gross = "STOP_LOSS", -1.0
                    elif invalid:
                        # Reaction is only known now: flatten the filled trade
                        # at this close, with normal transaction costs.
                        reason = "ENTRY_REACTION_EXIT_FILLED"
                        gross = ((close - entry) if long else (entry - close)) / risk
                        trade["exit_price"] = close
                elif (high >= trade["tp1"] + spread if long else low <= trade["tp1"] - spread):
                    reason = "EXPIRED_NO_FILL"
            else:
                if is_crypto(symbol) and trade.get("binance_executed") is True:
                    # Canlı Binance Futures pozisyonlarında TP1/TP2 kademeleri gerçek borsa emirlerinden
                    # (reconcile_with_binance) okunur; TP2 öncesi +1.5R gibi keyfi erken trailing KESİNLİKLE çalışmaz.
                    if (
                        status == "TP1_HIT"
                        and not trade.get("tp2_partial_hit")
                        and self.binance_executor
                    ):
                        mapping = self.binance_executor.map_symbol(symbol)
                        if mapping:
                            binance_symbol, scale = mapping
                            fut_ext = self.binance_executor.get_futures_candle_extremes(
                                binance_symbol, int(bar_time.timestamp() * 1000)
                            )
                            if fut_ext:
                                fut_h, fut_l = fut_ext[0] / scale, fut_ext[1] / scale
                                tp2_val = float(trade.get("tp2") or 0.0)
                                if (
                                    trade.get("trailing_mode") == "POST_TP2_RUNNER"
                                    and trade.get("tp2_partial_mode") is False
                                    and tp2_val > 0.0
                                    and ((fut_h >= tp2_val) if long else (fut_l <= tp2_val))
                                ):
                                    tp1_share = float(trade.get("tp1_realized_share") or TP1_CLOSE_RATIO)
                                    trade.update(
                                        tp1_realized_share=tp1_share,
                                        tp2_partial_hit=True,
                                        tp2_hit_at=event_time.isoformat(),
                                        tp2_realized_share=0.0,
                                        runner_realized_share=round(max(0.0, 1.0 - tp1_share), 4),
                                        tp2_realized_r=round(abs(tp2_val - entry) / risk, 4),
                                    )
                                    peak_px = max(tp2_val, fut_h) if long else min(tp2_val, fut_l)
                                    safe_close = min(close, fut_h) if long else max(close, fut_l)
                                    new_sl = self._compute_hybrid_trailing_sl(
                                        trade, peak_px, safe_close, df_15m=df_15m
                                    )
                                    self._apply_trailing_update(
                                        trade,
                                        new_sl,
                                        initial_activation=True,
                                        event_time=event_time,
                                        note_prefix="Futures havuz teması (Tam Runner): ",
                                    )
                                elif not trade.get("mid_profit_locked"):
                                    self._maybe_apply_mid_profit_lock(
                                        trade,
                                        fut_h if long else fut_l,
                                        event_time=event_time,
                                    )
                    elif (
                        status == "TRAILING_ACTIVE"
                        and trade.get("trailing_mode") == "POST_TP2_RUNNER"
                        and self.binance_executor
                    ):
                        mapping = self.binance_executor.map_symbol(symbol)
                        if mapping:
                            binance_symbol, scale = mapping
                            fut_ext = self.binance_executor.get_futures_candle_extremes(
                                binance_symbol, int(bar_time.timestamp() * 1000)
                            )
                            if fut_ext:
                                fut_h, fut_l = fut_ext[0] / scale, fut_ext[1] / scale
                                peak_px = fut_h if long else fut_l
                                safe_close = min(close, fut_h) if long else max(close, fut_l)
                                new_sl = self._compute_hybrid_trailing_sl(
                                    trade, peak_px, safe_close, df_15m=df_15m
                                )
                                self._apply_trailing_update(
                                    trade,
                                    new_sl,
                                    initial_activation=False,
                                    note_prefix="Futures izleyen takip: ",
                                )
                    remaining.append(trade)
                    continue

                # OHLC cannot establish ordering. Use the stop already in force
                # at bar open before targets or a newly tightened stop.
                stop_hit = low <= sl if long else high >= sl
                tp2_hit = high >= trade["tp2"] + spread if long else low <= trade["tp2"] - spread
                tp1_hit = high >= trade["tp1"] + spread if long else low <= trade["tp1"] - spread
                tp1_r = abs(trade["tp1"] - entry) / risk
                tp2_r = abs(trade["tp2"] - entry) / risk
                if stop_hit:
                    if status == "OPEN":
                        reason, gross = "STOP_LOSS", -1.0
                    else:
                        reason = "TRAILING_STOP" if (status == "TRAILING_ACTIVE" or trade.get("mid_profit_locked")) else "BREAK_EVEN"
                        sl_r = ((sl - entry) if long else (entry - sl)) / risk
                        tp1_share, tp2_share, runner_share, tp2_real_r = self._position_split_shares(
                            trade, tp2_val=trade["tp2"], entry=entry, risk=risk, long=long
                        )
                        gross = tp1_share * tp1_r + tp2_share * tp2_real_r + runner_share * sl_r
                    trade["ambiguous_exit_bar"] = bool(tp2_hit or tp1_hit)
                elif status == "OPEN" and tp2_hit:
                    # Aynı 1m barda hem TP1 (%50) hem TP2 (%30) aşıldıysa kalan %20 için Trailing Stop bir sonraki bar geçerli
                    trade.update(
                        status="TRAILING_ACTIVE",
                        trailing_mode="POST_TP2_RUNNER",
                        current_sl=entry,
                        tp1_hit_at=trade.get("tp1_hit_at") or event_time.isoformat(),
                        tp1_realized_share=TP1_CLOSE_RATIO,
                        tp2_partial_hit=True,
                        tp2_hit_at=event_time.isoformat(),
                        tp2_realized_share=TP2_CLOSE_RATIO,
                        runner_realized_share=TP2_RUNNER_RATIO,
                        tp2_realized_r=round(tp2_r, 4),
                    )
                    peak_px = max(float(trade["tp2"]), high) if long else min(float(trade["tp2"]), low)
                    new_sl = self._compute_hybrid_trailing_sl(trade, peak_px, close, df_15m=df_15m)
                    self._apply_trailing_update(trade, new_sl, initial_activation=True, event_time=event_time)
                elif tp1_hit and status == "OPEN":
                    trade.update(
                        status="TP1_HIT",
                        current_sl=entry,
                        tp1_hit_at=event_time.isoformat(),
                        tp1_realized_share=TP1_CLOSE_RATIO,
                    )
                    self._notify_lifecycle(
                        trade,
                        "TP1",
                        "Kapanmış 1m mumda TP1 (%50) teyit edildi; stop girişe (BE) çekildi. TP2 likidite havuzu bekleniyor.",
                    )
                    if self.binance_executor:
                        self.binance_executor.sync_outcome_event("EVENT_TP1_HIT", trade)
                elif status == "TP1_HIT" and tp2_hit:
                    # Hedef 2 (15m Likidite Havuzu) alındı -> %30 kâr alınır, kalan %20 için Hibrit İz Süren Stop devreye girer
                    trade.update(
                        tp1_realized_share=float(trade.get("tp1_realized_share") or TP1_CLOSE_RATIO),
                        tp2_partial_hit=True,
                        tp2_hit_at=event_time.isoformat(),
                        tp2_realized_share=TP2_CLOSE_RATIO,
                        runner_realized_share=TP2_RUNNER_RATIO,
                        tp2_realized_r=round(tp2_r, 4),
                    )
                    peak_px = max(float(trade["tp2"]), high) if long else min(float(trade["tp2"]), low)
                    new_sl = self._compute_hybrid_trailing_sl(trade, peak_px, close, df_15m=df_15m)
                    self._apply_trailing_update(trade, new_sl, initial_activation=True, event_time=event_time)
                elif status == "TP1_HIT":
                    self._maybe_apply_mid_profit_lock(trade, high if long else low, event_time=event_time)
                elif status == "TRAILING_ACTIVE":
                    peak_px = high if long else low
                    new_sl = self._compute_hybrid_trailing_sl(trade, peak_px, close, df_15m=df_15m)
                    self._apply_trailing_update(trade, new_sl, initial_activation=False)
            if reason:
                closed_ok = self._close_trade(trade, reason, gross, event_time)
                if closed_ok is False:
                    remaining.append(trade)
            else:
                remaining.append(trade)
        self.active_trades = remaining
        self._save_json(ACTIVE_TRADES_FILE, remaining)

    def _close_trade(self, trade, reason, gross, event_time) -> bool:
        trade_id = trade.get("id")
        if trade_id and any(t.get("id") == trade_id for t in self.closed_trades):
            logger.warning("Duplicate _close_trade skipped for %s (%s)", trade_id, reason)
            if self.binance_executor:
                try:
                    self.binance_executor.sync_outcome_event("EVENT_CLOSED", trade)
                except Exception as e:
                    logger.warning(f"Binance kapanis senkronizasyon hatasi: {e}")
            return True

        # Canli Binance islemlerinde pozisyon borsada sifirlandigi teyit edilmeden aktif takipten dusurme!
        is_live_binance = bool(
            is_crypto(trade.get("symbol", ""))
            and trade.get("binance_executed") is True
            and reason not in NO_FILL_REASONS
            and self.binance_executor
            and getattr(self.binance_executor, "live_trading", False)
            and self.binance_executor.is_configured()
        )
        synced_on_close = False
        if is_live_binance:
            if trade.get("exit_source") != "BINANCE_RECONCILE":
                try:
                    sync_ok = self.binance_executor.sync_outcome_event("EVENT_CLOSED", trade)
                except Exception as e:
                    logger.warning(f"Binance kapanis senkronizasyon hatasi: {e}")
                    sync_ok = False
                if sync_ok is False:
                    trade["status"] = "CLOSE_PENDING"
                    trade["pending_close_reason"] = reason
                    trade["pending_close_gross"] = gross
                    trade["close_requested_at"] = event_time.isoformat()
                    logger.critical(f"🚨 [KAPANIŞ BEKLEMEDE] {trade_id} borsada kapanış teyit edilemediği için aktif takipte tutuluyor.")
                    return False
                synced_on_close = True

        fee = 0.0 if reason in NO_FILL_REASONS else get_friction_config(trade["symbol"])["fee_r"]
        net = round(gross - fee, 6)
        multiplier = float(trade.get("risk_multiplier", 1.0))
        trade.update(status="CLOSED", close_reason=reason, r_result=round(gross, 6),
                     gross_r=round(gross, 6), net_r=net, fee_r=fee,
                     weighted_net_r=round(net * multiplier, 6), closed_at=event_time.isoformat())
        self.closed_trades.append(trade)
        self._save_json(CLOSED_LEDGER_FILE, self.closed_trades)
        logger.info("Trade closed: %s -> %s (%+.3fR)", trade["id"], reason, net)
        if reason not in NO_FILL_REASONS:
            usd_val = trade.get("realized_net_usd")
            usd_txt = f" | Borsa Net: {usd_val:+.2f} USDT" if usd_val is not None else ""
            self._notify_lifecycle(trade, reason, f"Net sonuç: {net:+.3f}R{usd_txt}")
        if self.binance_executor and not synced_on_close:
            try:
                self.binance_executor.sync_outcome_event("EVENT_CLOSED", trade)
            except Exception as e:
                logger.warning(f"Binance kapanis senkronizasyon hatasi: {e}")
        return True

    def reconcile_with_binance(self) -> List[Dict[str, Any]]:
        """Canlı Binance Futures pozisyonları ve gerçekleşen emirlerle aktif işlemleri eşleştirir."""
        executor = self.binance_executor
        if not (executor and executor.live_trading and executor.is_configured()):
            return []
        pos_map = executor.get_all_positions_map()
        if pos_map is None:
            return []

        reconciled: List[Dict[str, Any]] = []
        remaining: List[Dict[str, Any]] = []
        changed = False
        now_utc = datetime.now(timezone.utc)

        for trade in self.active_trades:
            symbol = trade["symbol"]
            status = trade.get("status")
            binance_exec = trade.get("binance_executed")
            if (
                not is_crypto(symbol)
                or binance_exec is False
                or status not in (
                    "PENDING_LIMIT",
                    "OPEN",
                    "TP1_HIT",
                    "TRAILING_ACTIVE",
                    "CLOSE_PENDING",
                    "EXIT_UNCONFIRMED",
                    "ORPHAN_MANAGED",
                )
            ):
                remaining.append(trade)
                continue

            mapping = executor.map_symbol(symbol)
            if not mapping and trade.get("binance_symbol"):
                binance_symbol, scale = trade["binance_symbol"], 1.0
            elif mapping:
                binance_symbol, scale = mapping
            else:
                remaining.append(trade)
                continue

            ext_fn = getattr(executor, "is_external_trawma_position", None)
            if status == "ORPHAN_MANAGED" and callable(ext_fn) and ext_fn(binance_symbol) is True:
                logger.info(f"ℹ️ [KARDEŞ BOT İZOLASYONU] {binance_symbol} Trawma (TRAWMA_*) pozisyonu olduğu için Begonya takibinden ayrıldı.")
                changed = True
                reconciled.append({"id": trade["id"], "symbol": symbol, "action": "EXTERNAL_TRAWMA_DETACHED"})
                continue

            pos_amt = pos_map.get(binance_symbol, 0.0)
            opened = utc_time(trade.get("opened_at") or now_utc.isoformat(), legacy_local=True)
            min_time_ms = int(opened.timestamp() * 1000) - 5000
            exit_side = "SELL" if trade.get("direction", "LONG") == "LONG" else "BUY"
            just_filled_limit = False

            if status == "PENDING_LIMIT":
                if pos_amt > 1e-8:
                    planned_qty = float(trade.get("planned_quantity") or trade.get("quantity") or 0.0)
                    init_qty = planned_qty if planned_qty > 0 else pos_amt
                    trade["planned_quantity"] = init_qty
                    if not trade.get("initial_quantity"):
                        trade["initial_quantity"] = init_qty
                    trade["filled_quantity"] = pos_amt
                    trade["binance_executed"] = True
                    trade["filled_at"] = trade.get("filled_at") or now_utc.isoformat()
                    if planned_qty > 0 and pos_amt < planned_qty * 0.95:
                        # Kısmi limit dolumunda planlanan toplam miktarı ezme!
                        trade["entry_partial_fill"] = True
                        trade["fill_model"] = "LIMIT_PARTIAL_FILL"
                    else:
                        trade["entry_partial_fill"] = False
                        trade["quantity"] = pos_amt
                        trade["initial_quantity"] = max(float(trade.get("initial_quantity") or 0.0), pos_amt)
                        trade["fill_model"] = "LIMIT_FILLED"
                    trade["status"] = "OPEN"
                    just_filled_limit = True
                    prot_ok = executor.ensure_limit_fill_protection(trade, pos_amt)
                    if prot_ok is False:
                        trade["tp1_update_pending"] = True
                    changed = True
                    logger.info(
                        f"🟢 [BINANCE SYNC] Limit giriş dolumu ({trade['fill_model']}): {trade['id']} "
                        f"({binance_symbol}, filled={pos_amt}, planned={trade['planned_quantity']})"
                    )
                else:
                    # Pozisyon henüz dolmamış, limit sırada bekliyor
                    remaining.append(trade)
                    continue
            elif pos_amt > 1e-8 and trade.get("entry_partial_fill"):
                prev_filled = float(trade.get("filled_quantity") or 0.0)
                planned_qty = float(trade.get("planned_quantity") or trade.get("quantity") or 0.0)
                if pos_amt > prev_filled + 1e-8:
                    trade["filled_quantity"] = pos_amt
                    if planned_qty > 0 and pos_amt >= planned_qty * 0.95:
                        trade["entry_partial_fill"] = False
                        trade["quantity"] = pos_amt
                        trade["initial_quantity"] = max(float(trade.get("initial_quantity") or 0.0), pos_amt)
                        trade["fill_model"] = "LIMIT_FILLED"
                    prot_ok = executor.ensure_limit_fill_protection(trade, pos_amt)
                    if prot_ok is False:
                        trade["tp1_update_pending"] = True
                    changed = True

            if pos_amt > 0 and binance_exec is None:
                trade["binance_executed"] = True
                if not trade.get("quantity"):
                    trade["quantity"] = pos_amt
                if not trade.get("initial_quantity"):
                    trade["initial_quantity"] = pos_amt
                if not trade.get("filled_quantity"):
                    trade["filled_quantity"] = pos_amt
                changed = True

            if pos_amt <= 1e-8:
                confirmed_amt = executor.get_open_position_amt(binance_symbol)
                if confirmed_amt is None or confirmed_amt > 1e-8:
                    remaining.append(trade)
                    continue
                summary = executor.get_recent_exit_summary(binance_symbol, exit_side, min_time_ms)
                if summary is None:
                    remaining.append(trade)
                    continue

                final_order = summary.get("final_order")
                if binance_exec is None and not final_order:
                    remaining.append(trade)
                    continue
                if not final_order and status != "CLOSE_PENDING" and (now_utc - opened).total_seconds() < 20:
                    remaining.append(trade)
                    continue

                entry = float(trade.get("entry") or 0.0)
                entry_raw = float(summary.get("entry_avg_price") or 0.0)
                if entry_raw > 0:
                    entry = entry_raw / scale
                    trade["entry"] = entry
                orig_sl = float(trade.get("original_sl") or entry)
                cur_sl = float(trade.get("current_sl") or orig_sl)
                tp1_val = float(trade.get("tp1") or entry)
                tp2_val = float(trade.get("tp2") or entry)
                risk = max(abs(entry - orig_sl), 1e-12)
                long = trade.get("direction", "LONG") == "LONG"
                if summary.get("realized_net_usd") is not None:
                    trade["realized_net_usd"] = float(summary["realized_net_usd"])

                if final_order:
                    exit_px_raw = float(summary.get("latest_avg_price") or 0.0)
                    exit_px = (exit_px_raw / scale) if exit_px_raw > 0 else cur_sl
                    ts_ms = int(summary.get("latest_time_ms") or 0)
                    event_time = (
                        datetime.fromtimestamp(ts_ms / 1000.0, tz=timezone.utc)
                        if ts_ms > 0
                        else now_utc
                    )
                    tp1_order = summary.get("tp1_order")
                    tp2_order = summary.get("tp2_order")
                    orig_qty_ref = float(
                        trade.get("initial_quantity")
                        or trade.get("planned_quantity")
                        or trade.get("filled_quantity")
                        or trade.get("quantity")
                        or 0.0
                    )
                    final_exec_qty = float(final_order.get("executedQty") or 0.0)
                    full_exit_without_tp1 = (
                        tp1_order is None
                        and tp2_order is None
                        and orig_qty_ref > 0
                        and final_exec_qty >= orig_qty_ref * 0.85
                    )
                    tp1_profitable = False
                    if tp1_order is not None and tp1_order is not final_order:
                        tp1_raw_chk = float(tp1_order.get("avgPrice") or tp1_order.get("price") or 0.0)
                        tp1_px_chk = (tp1_raw_chk / scale) if tp1_raw_chk > 0 else tp1_val
                        tp1_profitable = (tp1_px_chk > entry) if long else (tp1_px_chk < entry)

                    had_tp1 = (not full_exit_without_tp1) and (
                        tp1_profitable or status in ("TP1_HIT", "TRAILING_ACTIVE") or (tp2_order is not None)
                    )
                    if not had_tp1:
                        trade.pop("tp1_hit_at", None)
                        trade.pop("tp1_hit", None)

                    rem_r = ((exit_px - entry) if long else (entry - exit_px)) / risk
                    tp2_r = abs(tp2_val - entry) / risk
                    if had_tp1:
                        if tp1_order is not None:
                            tp1_raw = float(tp1_order.get("avgPrice") or tp1_order.get("price") or 0.0)
                            tp1_px = (tp1_raw / scale) if tp1_raw > 0 else tp1_val
                        else:
                            tp1_px = tp1_val
                        tp1_r = ((tp1_px - entry) if long else (entry - tp1_px)) / risk
                        tp1_share = float(trade.get("tp1_realized_share") or TP1_CLOSE_RATIO)

                        if tp2_order is not None and tp2_order is final_order:
                            runner_share = max(0.0, 1.0 - tp1_share)
                            gross = tp1_share * tp1_r + runner_share * rem_r
                            reason = "TP2_HIT"
                        elif tp2_order is not None and tp2_order is not final_order:
                            tp2_raw = float(tp2_order.get("avgPrice") or tp2_order.get("price") or 0.0)
                            tp2_px = (tp2_raw / scale) if tp2_raw > 0 else tp2_val
                            actual_tp2_r = ((tp2_px - entry) if long else (entry - tp2_px)) / risk
                            tp2_exec_qty = float(tp2_order.get("executedQty") or 0.0)
                            if orig_qty_ref > 0 and tp2_exec_qty > 0:
                                tp2_share = min(1.0 - tp1_share, tp2_exec_qty / orig_qty_ref)
                            else:
                                tp2_share = float(trade.get("tp2_realized_share") or TP2_CLOSE_RATIO)
                            runner_share = max(0.0, 1.0 - tp1_share - tp2_share)
                            gross = tp1_share * tp1_r + tp2_share * actual_tp2_r + runner_share * rem_r
                            trade["tp2_partial_hit"] = True
                            trade["tp2_realized_share"] = round(tp2_share, 4)
                            trade["runner_realized_share"] = round(runner_share, 4)
                            trade["tp2_realized_r"] = round(actual_tp2_r, 4)
                            reason = "TRAILING_STOP" if (status == "TRAILING_ACTIVE" or rem_r >= 0.25) else "BREAK_EVEN"
                        elif trade.get("tp2_partial_hit"):
                            tp2_share = float(
                                trade.get("tp2_realized_share")
                                if trade.get("tp2_realized_share") is not None
                                else (0.0 if trade.get("tp2_partial_mode") is False else TP2_CLOSE_RATIO)
                            )
                            runner_share = max(0.0, 1.0 - tp1_share - tp2_share)
                            actual_tp2_r = float(
                                trade.get("tp2_realized_r")
                                if trade.get("tp2_realized_r") is not None
                                else tp2_r
                            )
                            gross = tp1_share * tp1_r + tp2_share * actual_tp2_r + runner_share * rem_r
                            reason = "TRAILING_STOP" if (status == "TRAILING_ACTIVE" or rem_r >= 0.25) else "BREAK_EVEN"
                        else:
                            runner_share = max(0.0, 1.0 - tp1_share)
                            gross = tp1_share * tp1_r + runner_share * rem_r
                            if rem_r >= tp2_r - 0.05 and abs(tp2_val - entry) > 1e-12:
                                reason = "TP2_HIT"
                            elif status == "TRAILING_ACTIVE" or rem_r >= 0.25:
                                reason = "TRAILING_STOP"
                            else:
                                reason = "BREAK_EVEN"
                    else:
                        gross = rem_r
                        is_stop_order = (
                            bool(final_order.get("closePosition"))
                            or "STOP" in str(final_order.get("origType") or "")
                            or ((exit_px <= orig_sl * 1.001) if long else (exit_px >= orig_sl * 0.999))
                        )
                        if abs(tp2_val - entry) > 1e-12 and rem_r >= tp2_r - 0.05:
                            reason = "TP2_HIT"
                        elif is_stop_order:
                            reason = "STOP_LOSS"
                        else:
                            reason = "MANUAL_CLOSE"
                    trade["exit_price"] = exit_px
                    trade["exit_source"] = "BINANCE_RECONCILE"
                elif status == "CLOSE_PENDING" and trade.get("pending_close_reason"):
                    reason = trade.pop("pending_close_reason")
                    gross = float(trade.pop("pending_close_gross", 0.0))
                    event_time = now_utc
                    trade["exit_source"] = "BINANCE_RECONCILE"
                else:
                    checks = int(trade.get("unknown_exit_checks") or 0) + 1
                    trade["unknown_exit_checks"] = checks
                    trade["unknown_exit_last_checked_at"] = now_utc.isoformat()
                    if checks < 5:
                        trade["status"] = "EXIT_UNCONFIRMED"
                        logger.warning(
                            f"⚠️ [DOĞRULANAMAYAN ÇIKIŞ #{checks}/5] {symbol} borsada sıfır görünüyor ama çıkış emri henüz doğrulanamadı; bekleniyor."
                        )
                        changed = True
                        remaining.append(trade)
                        continue
                    event_time = now_utc
                    trade["exit_price"] = None
                    trade["exit_source"] = "BINANCE_EXIT_UNVERIFIED"
                    reason, gross = "EXIT_UNKNOWN_UNVERIFIED", 0.0
                    logger.critical(
                        f"🚨 [BİLİNMEYEN ÇIKIŞ] {symbol} 5 kontrolde de çıkış emri bulunamadı; uydurma SL/BE yazılmadan EXIT_UNKNOWN_UNVERIFIED kapatıldı."
                    )
                    self._notify_lifecycle(
                        trade,
                        reason,
                        "Borsada pozisyon sıfır ancak 5 kontrolde de çıkış emri doğrulanamadı. Manuel Binance geçmişi kontrolü gerekir.",
                    )

                for flag in (
                    "be_update_pending",
                    "pending_tp1_source",
                    "pending_tp1_event_time",
                    "tp1_update_pending",
                    "tp2_update_pending",
                    "trailing_sl_pending",
                    "sl_repair_pending",
                    "unknown_exit_checks",
                    "pending_close_reason",
                    "pending_close_gross",
                ):
                    trade.pop(flag, None)
                self._close_trade(trade, reason, gross, event_time)
                reconciled.append({"id": trade["id"], "symbol": symbol, "action": reason, "exit_price": trade.get("exit_price")})
                changed = True
                continue

            if status == "CLOSE_PENDING":
                logger.warning(f"⚠️ [KAPANIŞ BEKLEMEDE] {binance_symbol} borsada hâlâ açık (miktar={pos_amt}). Koruyucu SL kontrol ediliyor.")
                has_sl = executor.has_active_stop_loss(binance_symbol)
                if has_sl is False and trade.get("original_sl") is not None and trade.get("entry") is not None:
                    executor.restore_stop_loss(trade)
                executor.sync_outcome_event("EVENT_CLOSED", trade)
                remaining.append(trade)
                continue

            if status == "EXIT_UNCONFIRMED":
                trade["status"] = "TP1_HIT" if trade.get("tp1_hit_at") else "OPEN"
                trade.pop("unknown_exit_checks", None)
                changed = True

            be_retry = bool(trade.get("be_update_pending"))
            qty_expected = float(trade.get("filled_quantity") or trade.get("quantity") or 0.0)
            partial_tp_reduced = bool(not just_filled_limit and qty_expected > 0 and pos_amt <= qty_expected * 0.70)

            def _sync_tp1_be_transition(tp1_src_val: str, ev_time: datetime, manual_flag: bool) -> bool:
                sync_payload = {**trade, "tp1_source": tp1_src_val}
                sync_ok = executor.sync_outcome_event("EVENT_TP1_HIT", sync_payload)
                if sync_ok is False:
                    return False
                desc = (
                    "Binance üzerinde manuel %50 kâr alımı algılandı; kalan yarının stopu girişte."
                    if manual_flag
                    else "Binance Futures üzerinde TP1 gerçekleşti; kalan yarının stopu girişte (BE)."
                )
                trade.update(
                    status="TP1_HIT",
                    current_sl=float(trade["entry"]),
                    tp1_hit_at=ev_time.isoformat(),
                    tp1_source=tp1_src_val,
                    tp1_realized_share=float(trade.get("tp1_realized_share") or TP1_CLOSE_RATIO),
                    quantity=pos_amt,
                )
                for k in ("tp2_update_pending", "tp2_partial_mode", "tp2_planned_qty", "runner_planned_qty"):
                    if k in sync_payload:
                        trade[k] = sync_payload[k]
                trade.pop("be_update_pending", None)
                trade.pop("pending_tp1_source", None)
                trade.pop("pending_tp1_event_time", None)
                self._notify_lifecycle(trade, "TP1", desc)
                reconciled.append({"id": trade["id"], "symbol": symbol, "action": "TP1_HIT"})
                return True

            if trade.get("status") in ("PENDING_LIMIT", "OPEN") and (be_retry or partial_tp_reduced):
                summary = executor.get_recent_exit_summary(binance_symbol, exit_side, min_time_ms)
                tp1_order = summary.get("tp1_order") if summary else None
                final_ord = summary.get("final_order") if summary else None
                exit_cand = tp1_order or final_ord

                entry = float(trade.get("entry") or 0.0)
                long = (trade.get("direction") == "LONG")
                cand_px = float(exit_cand.get("avgPrice") or exit_cand.get("price") or 0.0) if exit_cand else 0.0
                scaled_cand_px = (cand_px / scale) if cand_px > 0 else 0.0
                is_profitable_exit = bool(
                    exit_cand and scaled_cand_px > 0 and ((scaled_cand_px > entry) if long else (scaled_cand_px < entry))
                )

                if exit_cand and cand_px > 0 and is_profitable_exit:
                    ts_ms = int(exit_cand.get("updateTime") or exit_cand.get("time") or 0)
                    event_time = (
                        datetime.fromtimestamp(ts_ms / 1000.0, tz=timezone.utc)
                        if ts_ms > 0
                        else now_utc
                    )
                    is_manual = (exit_cand is not tp1_order)
                    tp1_src = "BINANCE_MANUAL_TP1" if is_manual else "BINANCE_RECONCILE"
                    if _sync_tp1_be_transition(tp1_src, event_time, is_manual):
                        changed = True
                    else:
                        logger.warning(f"⚠️ {symbol} kısmi kâr sonrası BE SL güncellenemedi; be_update_pending ile sonraki döngüde tekrar denenecek.")
                        if not trade.get("planned_quantity"):
                            trade["planned_quantity"] = qty_expected
                        trade["quantity"] = pos_amt
                        trade["filled_quantity"] = pos_amt
                        trade["be_update_pending"] = True
                        trade["pending_tp1_source"] = tp1_src
                        trade["pending_tp1_event_time"] = event_time.isoformat()
                        changed = True
                elif be_retry and trade.get("pending_tp1_event_time"):
                    tp1_src = trade.get("pending_tp1_source") or "BINANCE_RECONCILE"
                    is_manual = (tp1_src == "BINANCE_MANUAL_TP1")
                    event_time = utc_time(trade["pending_tp1_event_time"])
                    if _sync_tp1_be_transition(tp1_src, event_time, is_manual):
                        changed = True
                elif exit_cand and cand_px > 0 and not is_profitable_exit and partial_tp_reduced:
                    logger.warning(
                        f"⚠️ [MANUEL KISMİ KAPAMA (KÂR DIŞI)] {symbol} çıkış={scaled_cand_px}, giriş={entry}. "
                        f"TP1 sayılmaz, orijinal SL ({trade.get('original_sl')}) korunuyor."
                    )
                    trade["quantity"] = pos_amt
                    trade["filled_quantity"] = pos_amt
                    trade["partial_manual_reduced_at"] = now_utc.isoformat()
                    executor._notify(
                        f"ℹ️ KISMİ MANUEL AZALTIM ({binance_symbol})",
                        f"• Çıkış Fiyatı: <code>{cand_px}</code> (Giriş: <code>{entry * scale:.6g}</code>)\n"
                        f"• Kârlı TP1 olmadığı için orijinal SL korunuyor. Kalan: <code>{pos_amt}</code>",
                    )
                    reconciled.append({"id": trade["id"], "symbol": symbol, "action": "MANUAL_PARTIAL_REDUCE"})
                    changed = True

            # TP2 (%30 15m Likidite Havuzu) Kısmi Kâr Alımı -> Hibrit Trailing Stop Aktivasyonu (%20 Runner)
            if (
                pos_amt > 1e-8
                and trade.get("status") in ("TP1_HIT", "TRAILING_ACTIVE")
                and trade.get("trailing_mode") == "POST_TP2_RUNNER"
                and (not trade.get("tp2_partial_hit") or trade.get("trailing_sl_pending"))
            ):
                trailing_retry = bool(trade.get("trailing_sl_pending"))
                cur_ref_qty = float(trade.get("quantity") or 0.0)
                tp2_reduced = bool(cur_ref_qty > 0 and pos_amt <= cur_ref_qty * 0.75)
                if trailing_retry or tp2_reduced:
                    entry = float(trade.get("entry") or 0.0)
                    orig_sl = float(trade.get("original_sl") or entry)
                    risk = max(abs(entry - orig_sl), 1e-12)
                    long = (trade.get("direction") == "LONG")
                    tp2_val = float(trade.get("tp2") or 0.0)

                    fill_px = float(trade.get("peak_price") or tp2_val or entry)
                    event_time = now_utc
                    tp2_confirmed = trailing_retry

                    if not trade.get("tp2_partial_hit"):
                        summary = executor.get_recent_exit_summary(binance_symbol, exit_side, min_time_ms)
                        tp2_order = summary.get("tp2_order") if summary else None
                        final_ord = summary.get("final_order") if summary else None
                        tp1_ts_ms = int(utc_time(trade["tp1_hit_at"]).timestamp() * 1000) if trade.get("tp1_hit_at") else 0
                        tp2_cand = tp2_order or (
                            final_ord
                            if (
                                final_ord is not None
                                and float(final_ord.get("executedQty") or 0.0) > 0
                                and "_TP1" not in str(final_ord.get("clientOrderId", ""))
                                and int(final_ord.get("updateTime") or final_ord.get("time") or 0) > tp1_ts_ms
                            )
                            else None
                        )
                        cand_px = float(tp2_cand.get("avgPrice") or tp2_cand.get("price") or 0.0) if tp2_cand else 0.0
                        scaled_cand_px = (cand_px / scale) if cand_px > 0 else 0.0
                        is_at_or_near_tp2 = bool(
                            tp2_cand
                            and tp2_val > 0
                            and scaled_cand_px > 0
                            and ((scaled_cand_px >= tp2_val * 0.995) if long else (scaled_cand_px <= tp2_val * 1.005))
                        )
                        if tp2_order is not None or is_at_or_near_tp2:
                            tp2_confirmed = True
                            ts_ms = int((tp2_cand or {}).get("updateTime") or (tp2_cand or {}).get("time") or 0)
                            if ts_ms > 0:
                                event_time = datetime.fromtimestamp(ts_ms / 1000.0, tz=timezone.utc)
                            fill_px = scaled_cand_px if scaled_cand_px > 0 else tp2_val
                            orig_qty_ref = float(
                                trade.get("initial_quantity")
                                or trade.get("planned_quantity")
                                or trade.get("filled_quantity")
                                or cur_ref_qty * 2.0
                            )
                            tp1_share = float(trade.get("tp1_realized_share") or TP1_CLOSE_RATIO)
                            tp2_exec_qty = float((tp2_cand or {}).get("executedQty") or 0.0)
                            if orig_qty_ref > 0 and tp2_exec_qty > 0:
                                tp2_share = min(1.0 - tp1_share, tp2_exec_qty / orig_qty_ref)
                            else:
                                tp2_share = max(0.0, min(1.0 - tp1_share, (cur_ref_qty - pos_amt) / max(orig_qty_ref, 1e-12)))
                            runner_share = max(0.0, 1.0 - tp1_share - tp2_share)
                            tp2_real_r = ((fill_px - entry) if long else (entry - fill_px)) / risk if fill_px > 0 else float(trade.get("rr_ratio") or 3.0)
                            trade.update(
                                tp2_partial_hit=True,
                                tp2_hit_at=trade.get("tp2_hit_at") or event_time.isoformat(),
                                tp2_realized_share=round(tp2_share, 4),
                                runner_realized_share=round(runner_share, 4),
                                tp2_realized_r=round(tp2_real_r, 4),
                                tp2_update_pending=False,
                                quantity=pos_amt,
                            )

                    if tp2_confirmed:
                        live_close = fill_px
                        if hasattr(executor, "get_futures_market_price"):
                            raw_px = executor.get_futures_market_price(binance_symbol, exit_side)
                            if isinstance(raw_px, (int, float)) and raw_px > 0:
                                live_close = float(raw_px) / scale
                        peak_candidates = [x for x in (float(trade.get("peak_price") or 0.0), fill_px, tp2_val) if x > 0]
                        peak_px = (max(peak_candidates) if long else min(peak_candidates)) if peak_candidates else entry
                        new_sl = self._compute_hybrid_trailing_sl(
                            trade,
                            peak_price=peak_px,
                            current_close=live_close,
                            df_15m=None,
                        )
                        if self._apply_trailing_update(
                            trade,
                            new_sl=new_sl,
                            initial_activation=True,
                            event_time=event_time,
                            note_prefix="Binance Futures %30 TP2 doldu! ",
                        ):
                            reconciled.append({"id": trade["id"], "symbol": symbol, "action": "TP2_PARTIAL_TRAILING_ACTIVE"})
                        else:
                            trade["status"] = "TRAILING_ACTIVE"
                            trade["trailing_sl_pending"] = True
                        changed = True

            # Açık canlı pozisyonda SL/TP emri eksikse tespit edip geri yükle veya tekrar dene
            if pos_amt > 1e-8 and trade.get("status") in ("OPEN", "TP1_HIT", "TRAILING_ACTIVE", "ORPHAN_MANAGED"):
                has_sl = executor.has_active_stop_loss(binance_symbol)
                if has_sl is False:
                    logger.critical(f"🚨 [STOPSUZ İŞLEM VAR] {binance_symbol} pozisyonunda aktif SL yok! Geri yükleniyor...")
                    if trade.get("original_sl") is not None and trade.get("entry") is not None:
                        restored = executor.restore_stop_loss(trade)
                        trade["sl_repair_pending"] = (restored is False)
                    else:
                        trade["sl_repair_pending"] = True
                    if trade.get("sl_repair_pending") and not trade.get("no_sl_alerted"):
                        trade["no_sl_alerted"] = True
                        executor._notify(
                            f"🚨 STOPSUZ İŞLEM VAR ({binance_symbol})",
                            f"• Sembol: <b>{binance_symbol}</b> ({trade.get('direction', '?')})\n"
                            f"• Aktif SL bulunamadı ve otomatik geri yüklenemedi.\n"
                            f"• Pozisyon otomatik KAPATILMADI; lütfen Binance üzerinden stop kontrolü yapın.",
                        )
                    changed = True
                elif has_sl is True and (trade.get("sl_repair_pending") or trade.get("no_sl_alerted")):
                    trade["sl_repair_pending"] = False
                    trade.pop("no_sl_alerted", None)
                    changed = True

                if (trade.get("tp1_update_pending") or trade.get("tp2_update_pending")) and hasattr(executor, "ensure_take_profit_orders"):
                    stage = "TP2" if trade.get("tp2_update_pending") else "TP1"
                    if executor.ensure_take_profit_orders(trade, pos_amt, stage=stage):
                        changed = True

            remaining.append(trade)

        # Borsa üzerinde olup yerel aktif defterde kaydı bulunmayan yetim pozisyonları keşfet ve yönetime al
        covered_symbols = set()
        for t in remaining:
            if t.get("status") in (
                "PENDING_LIMIT",
                "OPEN",
                "TP1_HIT",
                "TRAILING_ACTIVE",
                "CLOSE_PENDING",
                "EXIT_UNCONFIRMED",
                "ORPHAN_MANAGED",
            ):
                if t.get("binance_symbol"):
                    covered_symbols.add(t["binance_symbol"])
                else:
                    mp = executor.map_symbol(t.get("symbol", ""))
                    if mp:
                        covered_symbols.add(mp[0])

        details_map = None
        for bsym, raw_amt in pos_map.items():
            amt_val = float(raw_amt or 0.0)
            if amt_val <= 1e-8 or bsym in covered_symbols:
                continue
            ext_fn = getattr(executor, "is_external_trawma_position", None)
            if callable(ext_fn) and ext_fn(bsym) is True:
                logger.debug(f"Kardeş bot (TRAWMA_*) açık pozisyonu yetim taramasından hariç tutuldu: {bsym}")
                continue
            confirmed_amt = executor.get_open_position_amt(bsym)
            if confirmed_amt is not None:
                if confirmed_amt <= 1e-8:
                    continue
                amt_val = float(confirmed_amt)
            if details_map is None and hasattr(executor, "get_positions_detailed"):
                details_map = executor.get_positions_detailed()
            det = details_map.get(bsym) if isinstance(details_map, dict) else None
            local_rec = None
            for rec in reversed(getattr(executor, "orders", []) or []):
                if rec.get("binance_symbol") == bsym:
                    local_rec = rec
                    break
            if bsym.startswith("1000") and bsym.endswith("USDT"):
                sym = f"{bsym[4:-4]}/USD"
            elif bsym.endswith("USDT"):
                sym = f"{bsym[:-4]}/USD"
            else:
                sym = bsym
            direction = (det or {}).get("direction") or (local_rec or {}).get("direction") or "LONG"
            entry_px = (det or {}).get("entryPrice") or (local_rec or {}).get("entry")
            orig_sl = (local_rec or {}).get("sl")
            has_sl = executor.has_active_stop_loss(bsym)
            orphan_trade = {
                "id": f"ORPHAN_{bsym}_{int(now_utc.timestamp())}",
                "symbol": sym,
                "binance_symbol": bsym,
                "direction": direction,
                "entry": entry_px,
                "original_sl": orig_sl,
                "current_sl": orig_sl,
                "tp1": (local_rec or {}).get("tp1"),
                "tp2": (local_rec or {}).get("tp2"),
                "quantity": amt_val,
                "status": "ORPHAN_MANAGED",
                "binance_executed": True,
                "opened_at": now_utc.isoformat(),
                "orphan_detected_at": now_utc.isoformat(),
                "has_active_sl": bool(has_sl),
                "sl_repair_pending": (has_sl is False),
            }
            if has_sl is False and entry_px and orig_sl:
                if executor.restore_stop_loss(orphan_trade):
                    orphan_trade["sl_repair_pending"] = False
                    orphan_trade["has_active_sl"] = True
            remaining.append(orphan_trade)
            changed = True
            reconciled.append(
                {
                    "id": orphan_trade["id"],
                    "symbol": sym,
                    "binance_symbol": bsym,
                    "action": "ORPHAN_POSITION_DETECTED",
                    "quantity": amt_val,
                    "has_active_sl": orphan_trade["has_active_sl"],
                }
            )
            logger.critical(
                f"🚨 [YETİM BORSA POZİSYONU KEŞFEDİLDİ] {bsym} (miktar={amt_val}, sl_aktif={orphan_trade['has_active_sl']}) takip defterine alındı."
            )
            executor._notify(
                f"🚨 YETİM POZİSYON TESPİT EDİLDİ ({bsym})",
                f"• Yerel defterde kaydı olmayan açık Binance pozisyonu tespit edilip <code>ORPHAN_MANAGED</code> durumuna alındı.\n"
                f"• Miktar: <code>{amt_val}</code> | Aktif SL: <code>{orphan_trade['has_active_sl']}</code>",
            )

        if changed:
            self.active_trades = remaining
            self._save_json(ACTIVE_TRADES_FILE, remaining)
        return reconciled

    def get_monthly_counters(self, current_dt: Optional[datetime] = None) -> Dict[str, Any]:
        """O anki aya ait gerçek TP1, TP2, BE, Manuel ve SL sayaçları ile Net R/USDT performansını döndürür."""
        if current_dt is None:
            current_dt = datetime.now()
        month_key = current_dt.strftime("%Y-%m")
        live_mode = bool(self.binance_executor and self.binance_executor.live_trading)

        def _in_scope(t: Dict[str, Any], date_field: str) -> bool:
            if utc_time(t.get(date_field) or t["opened_at"], legacy_local=True).astimezone(TRT).strftime("%Y-%m") != month_key:
                return False
            if live_mode and t.get("binance_executed") is not True:
                return False
            return True

        def _dedupe_by_id(trades: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
            seen = {}
            ordered: List[Dict[str, Any]] = []
            for t in trades:
                tid = t.get("id")
                if not tid:
                    ordered.append(t)
                else:
                    if tid not in seen:
                        ordered.append(t)
                        seen[tid] = len(ordered) - 1
                    else:
                        ordered[seen[tid]] = t
            return ordered

        month_closed = _dedupe_by_id([t for t in self.closed_trades if _in_scope(t, "closed_at")])
        month_active = _dedupe_by_id([t for t in self.active_trades if _in_scope(t, "opened_at")])

        def _had_real_tp1(t: Dict[str, Any]) -> bool:
            return bool(
                t.get("tp1_hit")
                or t.get("tp1_hit_at")
                or t.get("close_reason") in ["TP2_HIT", "TRAILING_STOP"]
            )

        def _had_real_tp2(t: Dict[str, Any]) -> bool:
            return bool(
                t.get("tp2_partial_hit")
                or t.get("tp2_hit_at")
                or t.get("close_reason") == "TP2_HIT"
            )

        def _summarize_scope(closed_rows: List[Dict[str, Any]], active_rows: List[Dict[str, Any]]) -> Dict[str, Any]:
            sl_cnt = sum(1 for t in closed_rows if t.get("close_reason") == "STOP_LOSS")
            be_cnt = sum(
                1 for t in closed_rows
                if (t.get("close_reason") == "BREAK_EVEN" and _had_real_tp1(t))
                or t.get("close_reason") == "TRAILING_STOP"
            )
            tp2_cnt = sum(1 for t in closed_rows if _had_real_tp2(t)) + sum(
                1 for t in active_rows if _had_real_tp2(t)
            )
            manual_cnt = sum(1 for t in closed_rows if t.get("close_reason") == "MANUAL_CLOSE")
            active_tp1_cnt = sum(1 for t in active_rows if t.get("status") in ["TP1_HIT", "TRAILING_ACTIVE"])
            closed_tp1_cnt = sum(1 for t in closed_rows if _had_real_tp1(t))
            tp1_cnt = active_tp1_cnt + closed_tp1_cnt
            valid_cls = [t for t in closed_rows if t.get("close_reason") not in NO_FILL_REASONS]
            def _sane_r(val: Any) -> float:
                try:
                    f = float(val)
                except (TypeError, ValueError):
                    return 0.0
                return f if abs(f) <= 50.0 else 0.0

            c_gross_r = sum(_sane_r(t.get("gross_r", t.get("r_result", 0.0))) for t in valid_cls)
            c_net_r = sum(_sane_r(t.get("net_r", _sane_r(t.get("r_result", 0.0)) - 0.08)) for t in valid_cls)
            usd_vals = [float(t["realized_net_usd"]) for t in valid_cls if t.get("realized_net_usd") is not None]
            return {
                "trade_count": len(valid_cls),
                "tp1_count": tp1_cnt,
                "tp2_count": tp2_cnt,
                "be_count": be_cnt,
                "sl_count": sl_cnt,
                "manual_count": manual_cnt,
                "gross_r": round(c_gross_r, 2),
                "net_r": round(c_net_r, 2),
                "realized_net_usd": round(sum(usd_vals), 2) if usd_vals else None,
                "weighted_net_r": round(sum(t["weighted_net_r"] for t in valid_cls if "weighted_net_r" in t), 6),
                "weighted_trade_count": sum("weighted_net_r" in t for t in valid_cls),
            }

        month_summary = _summarize_scope(month_closed, month_active)
        all_closed_scope = _dedupe_by_id([t for t in self.closed_trades if (not live_mode or t.get("binance_executed") is True)])
        all_active_scope = _dedupe_by_id([t for t in self.active_trades if (not live_mode or t.get("binance_executed") is True)])
        all_time_summary = _summarize_scope(all_closed_scope, all_active_scope)

        active_locked_gross_r = 0.0
        active_locked_net_r = 0.0
        for t in month_active:
            if t.get("status") in ["TP1_HIT", "TRAILING_ACTIVE"]:
                tp1_sh = float(t.get("tp1_realized_share") or TP1_CLOSE_RATIO)
                g = float(t.get("tp1_r", 1.0)) * tp1_sh
                realized_sh = tp1_sh
                if t.get("tp2_partial_hit"):
                    tp2_sh = float(t.get("tp2_realized_share") or 0.0)
                    if tp2_sh > 0:
                        g += float(t.get("tp2_realized_r", t.get("rr_ratio", 3.0))) * tp2_sh
                        realized_sh += tp2_sh
                active_locked_gross_r += round(g, 2)
                active_locked_net_r += round(g - 0.08 * realized_sh, 2)

        total_gross_r = round(month_summary["gross_r"] + active_locked_gross_r, 2)
        total_net_r = round(month_summary["net_r"] + active_locked_net_r, 2)

        tr_months = {
            1: "Ocak", 2: "Şubat", 3: "Mart", 4: "Nisan", 5: "Mayıs", 6: "Haziran",
            7: "Temmuz", 8: "Ağustos", 9: "Eylül", 10: "Ekim", 11: "Kasım", 12: "Aralık"
        }
        month_display = f"{tr_months.get(current_dt.month, '')} {current_dt.year}".strip()

        return {
            "month_display": month_display,
            "month_key": month_key,
            "live_only": live_mode,
            **month_summary,
            "total_gross_r": total_gross_r,
            "total_net_r": total_net_r,
            "all_time": all_time_summary,
        }

    def _send_telegram_html(self, msg: str) -> bool:
        if not self.notifier or not self.notifier.is_configured():
            return False
        try:
            import requests
            url = f"https://api.telegram.org/bot{self.notifier.token}/sendMessage"
            r = requests.post(
                url,
                json={"chat_id": self.notifier.chat_id, "text": msg, "parse_mode": "HTML"},
                timeout=10,
            )
            return r.status_code == 200
        except Exception as e:
            logger.error(f"Telegram durum guncellemesi hatasi: {e}")
            return False

    def _format_counter_lines(self, counters: Dict[str, Any]) -> List[str]:
        scope_lbl = "Canli Borsa" if counters.get("live_only") else "Genel"
        lines = [
            f"<b>AYLIK RESMI SAYAC ({counters['month_display']} | Ayin 1'inden Bugune | {scope_lbl} | {counters['trade_count']} Islem):</b>",
            f"<b>TP1 Vurulan:</b> <code>{counters['tp1_count']}</code> (Tam TP2: <code>{counters['tp2_count']}</code>)",
            f"<b>BE / Kar Stopu:</b> <code>{counters['be_count']}</code> | <b>Manuel:</b> <code>{counters.get('manual_count', 0)}</code>",
            f"<b>SL (Stop Loss):</b> <code>{counters['sl_count']}</code>",
            f"<b>Aylik Brut / Net R:</b> <code>{counters['gross_r']:+.2f}R</code> / <code>{counters['net_r']:+.2f}R</code>",
        ]
        if counters.get("realized_net_usd") is not None:
            lines.append(f"<b>Aylik Kapanan Net Kar/Zarar:</b> <code>{counters['realized_net_usd']:+.2f} USDT</code>")
        all_time = counters.get("all_time")
        if isinstance(all_time, dict):
            all_usd = f" | <code>{all_time['realized_net_usd']:+.2f} USDT</code>" if all_time.get("realized_net_usd") is not None else ""
            lines.extend([
                f"<b>GENEL TOPLAM (Tum Zamanlar | {all_time['trade_count']} Islem):</b>",
                f"<b>Genel TP1 / TP2 / BE / SL:</b> <code>{all_time['tp1_count']}</code> / <code>{all_time['tp2_count']}</code> / <code>{all_time['be_count']}</code> / <code>{all_time['sl_count']}</code>",
                f"<b>Genel Net R / PnL:</b> <code>{all_time['net_r']:+.2f}R</code>{all_usd}",
            ])
        if self.binance_executor and self.binance_executor.live_trading and self.binance_executor.is_configured():
            bal = self.binance_executor.get_account_balance()
            if bal and not bal.get("simulated"):
                lines.append(
                    f"<b>Guncel Net Kasa:</b> <code>{bal['total_wallet_balance']:.2f} USDT</code> "
                    f"(Kullanilabilir: <code>{bal['available_usdt']:.2f} USDT</code>)"
                )
        return lines

    def _notify_lifecycle(self, trade: Dict[str, Any], event_type: str, details: str):
        """Telegram'a anlik canli durum guncellemesi ve aylik TP/BE/SL sayaci atar."""
        if not NOTIFY_TRADE_LIFECYCLE or not self.notifier.is_configured():
            return

        counters = self.get_monthly_counters()

        if event_type == "TP1":
            title = f"HEDEF 1 (TP1) VURULDU (Bu Ayin {counters['tp1_count']}. TP'si)"
        elif event_type == "TRAILING_SL":
            title = "IZ SUREN STOP AKTIF (Kar Koruma)"
        elif event_type == "TRAILING_STOP":
            title = f"IZ SUREN STOPLA KAPANDI ({trade.get('net_r', trade.get('r_result')):+.2f}R Net)"
        elif event_type == "TP2_HIT":
            title = f"TAM KAZANC (TP2) (Bu Ayin {counters['tp2_count']}. Tam Hedefi)"
        elif event_type == "BREAK_EVEN":
            title = f"BASABAS KAPANDI (BE) (Bu Ayin {counters['be_count']}. BE'si)"
        elif event_type == "MANUAL_CLOSE":
            title = f"MANUEL KAPATILDI ({trade.get('net_r', trade.get('r_result')):+.2f}R Net)"
        elif event_type == "STOP_LOSS":
            title = f"STOP LOSS OLDU (Bu Ayin {counters['sl_count']}. Stop'u)"
        else:
            title = event_type

        curr_sl = trade.get("current_sl", trade.get("original_sl", 0.0))
        entry_p = trade.get("entry", 0.0)
        tp1_p = trade.get("tp1", 0.0)
        tp2_p = trade.get("tp2", 0.0)
        st = trade.get("status", "OPEN")

        if st == "TRAILING_ACTIVE":
            sl_badge = f"Kilitli Karda (+{trade.get('trailing_r', 1.0)}R)"
        elif st == "TP1_HIT":
            sl_badge = "0 Risk (Giriste / Basabas)"
        else:
            sl_badge = "Baslangic SL"

        pool_tag = f" ({trade['tp2_pool_type']})" if trade.get("tp2_pool_type") else ""
        lines = [
            "<b>BEGONYA 00 | ISLEM GUNCELLEMESI</b>",
            "----------------------",
            f"<b>DURUM:</b> {title}",
            f"<b>ENSTRUMAN:</b> <code>{trade['symbol']}</code> ({trade['direction']})",
            f"<b>GIRIS:</b> <code>{entry_p}</code> | <b>GUNCEL SL:</b> <code>{curr_sl}</code> ({sl_badge})",
            f"<b>HEDEF 1:</b> <code>{tp1_p}</code> | <b>HEDEF 2 (TP2{pool_tag}):</b> <code>{tp2_p}</code>",
            f"<b>ACIKLAMA:</b> {details}",
            "----------------------",
            *self._format_counter_lines(counters),
            "----------------------",
            f"<i>{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} TRT</i>",
        ]
        self._send_telegram_html("\n".join(lines))

    def send_wallet_summary_telegram(self, extra_lines: Optional[List[str]] = None) -> bool:
        """Duzeltilmis canli sayac, net gerceklesen sonuc ve guncel Net Kasa ozetini Telegram'a gonderir."""
        counters = self.get_monthly_counters()
        lines = [
            "<b>BEGONYA 00 | DUZELTILMIS SAYAC & NET KASA OZETI</b>",
            "----------------------",
            *self._format_counter_lines(counters),
        ]
        if extra_lines:
            lines.append("----------------------")
            lines.extend(extra_lines)
        lines.extend([
            "----------------------",
            f"<i>{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} TRT</i>",
        ])
        return self._send_telegram_html("\n".join(lines))

    def get_performance_stats(self) -> Dict[str, Any]:
        """Kapanmis tum islemlerin Win-Rate ve R istatistiklerini hesaplar."""
        valid = [t for t in self.closed_trades if t.get("close_reason") not in NO_FILL_REASONS]
        total = len(valid)
        if total == 0:
            return {"total_trades": 0, "win_rate": 0.0, "total_r": 0.0}

        wins = sum(1 for t in valid if t.get("r_result", 0.0) > 0)
        losses = sum(1 for t in valid if t.get("r_result", 0.0) < 0)
        total_r = sum(t.get("net_r", t.get("r_result", 0.0)) for t in valid)
        win_rate = round((wins / total) * 100, 1)

        return {
            "total_trades": total,
            "wins": wins,
            "losses": losses,
            "win_rate": win_rate,
            "total_r": round(total_r, 2),
        }
