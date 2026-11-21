"""
🌺 Begonya 00 - ORB (Opening Range Breakout) Seans Motoru
Londra, New York ve Tokyo Acilis Araligi Kirilim & Hacim Teyidi
"""

import pandas as pd
from typing import Dict, Any, Optional
from datetime import datetime, time, timezone
from .config import (
    ORB_RANGE_MINUTES,
    ORB_SESSIONS,
    ORB_ENABLED,
    ORB_ACTIVE_SESSIONS,
    ORB_MIN_BREAKOUT_VOL_RATIO,
    ORB_SL_MODE,
    SFP_RR_TARGET_1,
    SFP_RR_TARGET_2,
    round_price,
    WEEKEND_ORB_ENABLED,
    ENTRY_MODEL,
    is_crypto,
    ORB_LONDON_ATR_DAYS,
    ORB_LONDON_MAX_ASIA_ATR_RATIO,
)
from .orb_session_context import london_context
from .volume_anomaly import VolumeAnomalyDetector
from .entry_mechanics import calculate_ce_entry
from .liquidity_pools import resolve_15m_tp2_liquidity_target


def is_forex_symbol(symbol: str) -> bool:
    clean = symbol.replace("/", "").replace("-", "").upper()
    if is_crypto(symbol):
        return False
    if any(idx in clean for idx in ["NAS100", "QQQ", "SPY", "SPX", "US30", "GER40", "XAU", "GOLD", "SILVER", "XAG"]):
        return False
    return True


def _build_orb_targets(df_15m: pd.DataFrame, symbol: str, direction: str, entry: float, risk: float, close_price: float, fallback_atr: float) -> Dict[str, Any]:
    atr_15m = float((df_15m["high"] - df_15m["low"]).tail(14).mean()) if (df_15m is not None and len(df_15m) > 0) else fallback_atr
    if atr_15m <= 0:
        atr_15m = fallback_atr
    return resolve_15m_tp2_liquidity_target(
        direction=direction,
        entry=entry,
        risk=risk,
        atr=atr_15m,
        curr_close=close_price,
        symbol=symbol,
        df_15m=df_15m,
    )


class ORBDetector:
    def __init__(
        self,
        range_minutes: int = ORB_RANGE_MINUTES,
        min_vol_ratio: float = ORB_MIN_BREAKOUT_VOL_RATIO,
        volume_detector: Optional[VolumeAnomalyDetector] = None,
    ):
        self.range_minutes = range_minutes
        self.min_vol_ratio = min_vol_ratio
        self.volume_detector = volume_detector or VolumeAnomalyDetector()

    def _parse_session_time(self, t_str: str) -> time:
        parts = t_str.split(":")
        return time(int(parts[0]), int(parts[1]))

    def detect_orb(self, df: pd.DataFrame, symbol: str, *, hourly_history=None, as_of=None) -> Optional[Dict[str, Any]]:
        """
        Verilen veri setindeki son barlar icin aktif seansin ORB kirilimini tespit eder.
        """
        # Geliştirme 5: ORB Yalnızca Forex Paritelerinde Aktiftir (Endeks ve Kriptolarda sahte açılış iğneleri nedeniyle VETO)
        if not ORB_ENABLED or not is_forex_symbol(symbol):
            return None

        # Hafta Sonu Korumasi: Cumartesi ve Pazar gunleri kriptoda sahte kirilimlari onlemek icin ORB kesinlikle kapalidir!
        scan_time = pd.Timestamp(as_of if as_of is not None else datetime.now(timezone.utc))
        scan_time = scan_time.tz_localize('UTC') if scan_time.tzinfo is None else scan_time.tz_convert('UTC')
        if scan_time.weekday() in [5, 6] and not WEEKEND_ORB_ENABLED:
            return None

        if len(df) < 15:
            return None

        df = df.copy()
        df["datetime"] = pd.to_datetime(df["datetime"], utc=True)
        df = df[df.datetime + pd.Timedelta(minutes=15) <= scan_time]
        if len(df) < 15:
            return None

        last_bar = df.iloc[-1]
        last_dt = last_bar["datetime"]
        current_time = last_dt.time()
        current_date = last_dt.date()

        # Bugunun barlarini filtrele
        today_df = df[df["datetime"].dt.date == current_date]
        if len(today_df) < 3:
            return None

        # Hangi seanstayiz?
        for session_key, session_cfg in ORB_SESSIONS.items():
            if session_key not in ORB_ACTIVE_SESSIONS:
                continue
            context = None
            if session_key == "LONDON":
                context = london_context(df, hourly_history, session_cfg, self.range_minutes, scan_time,
                    ORB_LONDON_MAX_ASIA_ATR_RATIO, ORB_LONDON_ATR_DAYS)
                if context is None:
                    continue
                orb_bars = context['orb']
                post_orb_bars = context['post']
            else:
                orb_bars = None
            s_open = self._parse_session_time(session_cfg["open_utc"])
            s_close = self._parse_session_time(session_cfg["close_utc"])
            s_orb_end = self._parse_session_time(session_cfg["orb_window_end_utc"])

            # Eger seans suresindeysek ve ORB olusum suresi tamamlandiysa
            is_in_session = False
            if s_open <= s_close:
                is_in_session = (s_open <= current_time <= s_close)
            else:  # Geceyi asan seans
                is_in_session = (current_time >= s_open or current_time <= s_close)

            if session_key != 'LONDON' and not is_in_session:
                continue

            # ORB Penceresi barlarini topla
            if session_key == 'LONDON':
                pass  # Exact local-clock, half-open range already validated above.
            elif s_open <= s_orb_end:
                orb_bars = today_df[(today_df["datetime"].dt.time >= s_open) & (today_df["datetime"].dt.time <= s_orb_end)]
            else:
                orb_bars = today_df[(today_df["datetime"].dt.time >= s_open) | (today_df["datetime"].dt.time <= s_orb_end)]

            if len(orb_bars) == 0:
                continue

            orb_high = float(orb_bars["high"].max())
            orb_low = float(orb_bars["low"].min())
            orb_mid = (orb_high + orb_low) / 2.0
            orb_range = max(orb_high - orb_low, 1e-6)

            # ORB sonrasi olusan barlar (kirilim kontrolu)
            if session_key != 'LONDON':
                post_orb_bars = today_df[today_df["datetime"].dt.time > s_orb_end]
            if len(post_orb_bars) == 0:
                continue

            trigger_bar = post_orb_bars.iloc[-1]
            prev_bar = post_orb_bars.iloc[-2] if len(post_orb_bars) >= 2 else orb_bars.iloc[-1]

            t_close = float(trigger_bar["close"])
            t_open = float(trigger_bar["open"])
            t_high = float(trigger_bar["high"])
            t_low = float(trigger_bar["low"])
            t_range = max(t_high - t_low, 1e-8)
            t_body = abs(t_close - t_open)
            p_close = float(prev_bar["close"])

            # Hacim analizi ve EMA-20 Trend Uyumu
            vol_info = self.volume_detector.analyze(df, target_index=len(df) - 1)
            vol_ratio = vol_info["spike_ratio"]
            if session_key == 'LONDON' and vol_ratio < self.min_vol_ratio:
                continue
            ema20 = float(df["close"].ewm(span=20, adjust=False).mean().iloc[-1]) if len(df) >= 20 else t_close

            # 1. BULLISH ORB KIRILIMI
            if t_close > orb_high and p_close <= orb_high:
                # Trend Korumasi: Fiyat EMA-20 altindaysa sahte yukari kirilimdir (fakeout tuzağı)
                if t_close < ema20:
                    continue

                upper_wick = t_high - max(t_open, t_close)
                # Anti-Fakeout Filtresi: Üst fitil %35'ten fazlaysa sahte kırılım / tepe tuzağıdır
                if (upper_wick / t_range) > 0.35:
                    continue
                # Zayıf doji gövde veya kırmızı mumla kırılım kabul edilmez
                if (t_body / t_range) < 0.40 or t_close <= t_open:
                    continue

                ce_calc = calculate_ce_entry(
                    direction="LONG",
                    peak_or_valley=orb_mid if ORB_SL_MODE == "MIDPOINT" else orb_low,
                    trigger_price=orb_high,
                    close_price=t_close,
                    orb_level=orb_high,
                    atr=orb_range,
                    entry_model=ENTRY_MODEL,
                    tp1_r=SFP_RR_TARGET_1,
                    tp2_r=SFP_RR_TARGET_2,
                )
                entry = ce_calc["entry_price"]
                sl = ce_calc["stop_loss"]
                risk = ce_calc["risk_distance"]
                tps = _build_orb_targets(df, symbol, "LONG", entry, risk, t_close, orb_range)
                tp1 = tps["tp1"]
                tp2 = tps["tp2"]

                grade = "A+" if vol_ratio >= 1.8 else ("A" if vol_ratio >= self.min_vol_ratio else "B+")

                return {
                    **({'entry_deadline_utc': str(context['entry_deadline'])} if context else {}),
                    **({'london_context': {'version': 'daily-atr14-v1', 'orb_start_utc': str(context['start']),
                        'orb_end_utc': str(context['end']), 'daily_atr': context['daily_atr'],
                        'asia_range': context['asian_range'], 'asia_atr_ratio': context['ratio']}} if context else {}),
                    "strategy": "ORB_SESSION_BREAKOUT",
                    "setup_type": "BULLISH_ORB",
                    "direction": "LONG",
                    "session_name": session_cfg["name"],
                    "symbol": symbol,
                    "timeframe": "15m (15 Dakikalık)",
                    "grade": grade,
                    "datetime": trigger_bar["datetime"],
                    "entry": round_price(entry),
                    "entry_model": ce_calc["entry_model"],
                    "entry_source": ce_calc["entry_source"],
                    "is_limit": ce_calc["is_limit"],
                    "market_close_entry": round_price(t_close),
                    "stop_loss": round_price(sl),
                    "tp1": round_price(tp1),
                    "tp2": round_price(tp2),
                    "tp1_r": tps["tp1_r"],
                    "risk_pips": round_price(risk),
                    "rr_ratio": tps["rr_ratio"],
                    "tp1_note": tps["tp1_note"],
                    "tp2_note": tps["tp2_note"],
                    "tp2_source": tps["tp2_source"],
                    "tp2_pool_type": tps["tp2_pool_type"],
                    "tp2_pool_price": tps["tp2_pool_price"],
                    "tp2_timeframe": tps["tp2_timeframe"],
                    "orb_high": round_price(orb_high),
                    "orb_low": round_price(orb_low),
                    "orb_range": round_price(orb_range),
                    "volume_analysis": vol_info,
                    "trigger_candle_index": len(df) - 1,
                }

            # 2. BEARISH ORB KIRILIMI
            if t_close < orb_low and p_close >= orb_low:
                # Trend Korumasi: Fiyat EMA-20 ustundeyse sahte asagi kirilimdir (fakeout tuzağı)
                if t_close > ema20:
                    continue

                lower_wick = min(t_open, t_close) - t_low
                # Anti-Fakeout Filtresi: Alt fitil %35'ten fazlaysa dip tuzağıdır
                if (lower_wick / t_range) > 0.35:
                    continue
                if (t_body / t_range) < 0.40 or t_close >= t_open:
                    continue

                ce_calc = calculate_ce_entry(
                    direction="SHORT",
                    peak_or_valley=orb_mid if ORB_SL_MODE == "MIDPOINT" else orb_high,
                    trigger_price=orb_low,
                    close_price=t_close,
                    orb_level=orb_low,
                    atr=orb_range,
                    entry_model=ENTRY_MODEL,
                    tp1_r=SFP_RR_TARGET_1,
                    tp2_r=SFP_RR_TARGET_2,
                )
                entry = ce_calc["entry_price"]
                sl = ce_calc["stop_loss"]
                risk = ce_calc["risk_distance"]
                tps = _build_orb_targets(df, symbol, "SHORT", entry, risk, t_close, orb_range)
                tp1 = tps["tp1"]
                tp2 = tps["tp2"]

                grade = "A+" if vol_ratio >= 1.8 else ("A" if vol_ratio >= self.min_vol_ratio else "B+")

                return {
                    **({'entry_deadline_utc': str(context['entry_deadline'])} if context else {}),
                    **({'london_context': {'version': 'daily-atr14-v1', 'orb_start_utc': str(context['start']),
                        'orb_end_utc': str(context['end']), 'daily_atr': context['daily_atr'],
                        'asia_range': context['asian_range'], 'asia_atr_ratio': context['ratio']}} if context else {}),
                    "strategy": "ORB_SESSION_BREAKOUT",
                    "setup_type": "BEARISH_ORB",
                    "direction": "SHORT",
                    "session_name": session_cfg["name"],
                    "symbol": symbol,
                    "timeframe": "15m (15 Dakikalık)",
                    "grade": grade,
                    "datetime": trigger_bar["datetime"],
                    "entry": round_price(entry),
                    "entry_model": ce_calc["entry_model"],
                    "entry_source": ce_calc["entry_source"],
                    "is_limit": ce_calc["is_limit"],
                    "market_close_entry": round_price(t_close),
                    "stop_loss": round_price(sl),
                    "tp1": round_price(tp1),
                    "tp2": round_price(tp2),
                    "tp1_r": tps["tp1_r"],
                    "risk_pips": round_price(risk),
                    "rr_ratio": tps["rr_ratio"],
                    "tp1_note": tps["tp1_note"],
                    "tp2_note": tps["tp2_note"],
                    "tp2_source": tps["tp2_source"],
                    "tp2_pool_type": tps["tp2_pool_type"],
                    "tp2_pool_price": tps["tp2_pool_price"],
                    "tp2_timeframe": tps["tp2_timeframe"],
                    "orb_high": round_price(orb_high),
                    "orb_low": round_price(orb_low),
                    "orb_range": round_price(orb_range),
                    "volume_analysis": vol_info,
                    "trigger_candle_index": len(df) - 1,
                }

        return None
