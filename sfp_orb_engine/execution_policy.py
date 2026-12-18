"""Deterministic entry rules shared by live execution and research helpers."""
from datetime import datetime, timezone, timedelta
import math
import pandas as pd

from . import config

TRT = timezone(timedelta(hours=3))
NO_FILL_REASONS = {
    "INVALID_GHOST_SIGNAL", "EXPIRED_NO_FILL", "TIMEOUT_NO_FILL",
    "ENTRY_REACTION_REJECTED", "RISK_LIMIT_CANCELLED", "BINANCE_REJECTED",
    "EXIT_UNKNOWN_UNVERIFIED",
}


def utc_time(value, *, legacy_local=False):
    dt = pd.Timestamp(value).to_pydatetime()
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=TRT if legacy_local else timezone.utc)
    return dt.astimezone(timezone.utc)


def completed_bars(frame, minutes, now=None):
    if frame is None or frame.empty:
        return pd.DataFrame()
    df = frame.copy()
    df["datetime"] = pd.to_datetime(df["datetime"], utc=True)
    now = utc_time(now or datetime.now(timezone.utc))
    df = df[df.datetime + pd.Timedelta(minutes=minutes) <= now]
    return df.sort_values("datetime").drop_duplicates("datetime").reset_index(drop=True)


def higher_timeframe_features(frame, source_minutes=60):
    """UTC 4h features become available only at bucket close (no lookahead)."""
    df = frame.copy()
    df["datetime"] = pd.to_datetime(df["datetime"], utc=True)
    series = df.sort_values("datetime").drop_duplicates("datetime").set_index("datetime")["close"]
    groups = series.resample("4h", origin="start_day", label="left", closed="left")
    close = groups.last()[groups.count() == 240 // source_minutes].dropna()
    ema50 = close.ewm(span=50, adjust=False, min_periods=200).mean()
    ema200 = close.ewm(span=200, adjust=False, min_periods=200).mean()
    result = pd.DataFrame({"ema50": ema50, "ema200": ema200, "htf_close": close})
    result["trend"] = "UNKNOWN"
    ready = ema200.notna()
    result.loc[ready, "trend"] = "NEUTRAL"
    result.loc[ready & (close > ema50) & (ema50 > ema200), "trend"] = "BULLISH"
    result.loc[ready & (close < ema50) & (ema50 < ema200), "trend"] = "BEARISH"
    result.index += pd.Timedelta(hours=4)
    result.index.name = "available_at"
    return result.reset_index()


def higher_timeframe_trend(hourly, as_of):
    df = completed_bars(hourly, 60, as_of)
    if df.empty:
        return "UNKNOWN"
    features = higher_timeframe_features(df)
    features = features[features.available_at <= utc_time(as_of)]
    return str(features.iloc[-1].trend) if len(features) else "UNKNOWN"


def crypto_regime_status(hourly, as_of=None):
    """Evaluate closed BTC 4H volatility (ATR%) and trend efficiency (ER12) for crypto entries."""
    if not getattr(config, "ENABLE_MARKET_REGIME_FILTER", True):
        return {"allowed": True, "reason": "DISABLED", "atr_pct": None, "er12": None}

    now_utc = utc_time(as_of or datetime.now(timezone.utc))
    df = completed_bars(hourly, 60, now_utc)
    required = {"datetime", "high", "low", "close"}
    if df.empty or not required.issubset(df.columns):
        return {"allowed": True, "reason": "INSUFFICIENT_DATA", "atr_pct": None, "er12": None}

    indexed = df.set_index("datetime")
    ohlc = indexed.resample("4h", origin="start_day", label="left", closed="left").agg(
        {"high": "max", "low": "min", "close": "last"}
    )
    counts = indexed["close"].resample("4h", origin="start_day", label="left", closed="left").count()
    bars = ohlc[counts == 4].dropna().copy()
    bars["available_at"] = bars.index + pd.Timedelta(hours=4)
    bars = bars[bars["available_at"] <= now_utc]
    if len(bars) < 16:
        return {"allowed": True, "reason": "INSUFFICIENT_DATA", "atr_pct": None, "er12": None}

    prev_close = bars["close"].shift(1)
    tr = pd.concat(
        [
            bars["high"] - bars["low"],
            (bars["high"] - prev_close).abs(),
            (bars["low"] - prev_close).abs(),
        ],
        axis=1,
    ).max(axis=1)
    atr14 = float(tr.rolling(14).mean().iloc[-1])
    last_close = float(bars["close"].iloc[-1])
    if not math.isfinite(atr14) or not math.isfinite(last_close) or last_close <= 0:
        return {"allowed": True, "reason": "INSUFFICIENT_DATA", "atr_pct": None, "er12": None}

    atr_pct = round((atr14 / last_close) * 100.0, 2)
    closes = bars["close"].astype(float)
    net_move = abs(float(closes.iloc[-1]) - float(closes.iloc[-13]))
    path_move = float(closes.diff().abs().iloc[-12:].sum())
    er12 = round((net_move / path_move) if path_move > 0 else 0.0, 4)

    extreme_atr = float(getattr(config, "REGIME_EXTREME_ATR_PCT", 2.40))
    chop_atr = float(getattr(config, "REGIME_CHOP_ATR_PCT", 1.50))
    min_er = float(getattr(config, "REGIME_CHOP_MIN_ER", 0.35))

    if atr_pct >= extreme_atr:
        return {
            "allowed": False,
            "reason": "EXTREME_VOLATILITY",
            "atr_pct": atr_pct,
            "er12": er12,
            "as_of_4h": str(bars["available_at"].iloc[-1]),
        }
    if atr_pct >= chop_atr and er12 < min_er:
        return {
            "allowed": False,
            "reason": "CHOPPY_HIGH_VOL",
            "atr_pct": atr_pct,
            "er12": er12,
            "as_of_4h": str(bars["available_at"].iloc[-1]),
        }
    return {
        "allowed": True,
        "reason": "CLEAN_REGIME",
        "atr_pct": atr_pct,
        "er12": er12,
        "as_of_4h": str(bars["available_at"].iloc[-1]),
    }


def altcoin_market_breadth(hourly_by_symbol, as_of=None):
    """Causal breadth of closed 4H altcoin returns; shadow use only."""
    now_utc = utc_time(as_of or datetime.now(timezone.utc))
    move_threshold = float(getattr(config, "SHADOW_BREADTH_MOVE_THRESHOLD_PCT", 0.20))
    returns = []
    as_of_values = []
    for symbol, hourly in (hourly_by_symbol or {}).items():
        if not config.is_crypto(symbol) or symbol.replace("/", "").upper().startswith("BTC"):
            continue
        df = completed_bars(hourly, 60, now_utc)
        if df.empty or not {"datetime", "close"}.issubset(df.columns):
            continue
        indexed = df.set_index("datetime")["close"].astype(float)
        groups = indexed.resample("4h", origin="start_day", label="left", closed="left")
        closes = groups.last()[groups.count() == 4].dropna()
        if len(closes) < 2 or float(closes.iloc[-2]) <= 0:
            continue
        bar_close_at = closes.index[-1] + pd.Timedelta(hours=4)
        if bar_close_at > now_utc:
            continue
        returns.append((float(closes.iloc[-1]) / float(closes.iloc[-2]) - 1.0) * 100.0)
        as_of_values.append(bar_close_at)

    ups = sum(value >= move_threshold for value in returns)
    downs = sum(value <= -move_threshold for value in returns)
    neutral = len(returns) - ups - downs
    if ups > downs:
        direction, aligned = "LONG", ups
    elif downs > ups:
        direction, aligned = "SHORT", downs
    else:
        direction, aligned = "NEUTRAL", max(ups, downs)
    share = round(aligned / len(returns), 4) if returns else 0.0
    min_assets = int(getattr(config, "SHADOW_BREADTH_MIN_ASSETS", 10))
    min_consensus = float(getattr(config, "SHADOW_BREADTH_MIN_CONSENSUS", 0.60))
    ready = len(returns) >= min_assets
    coherent = ready and share >= min_consensus and direction != "NEUTRAL"
    return {
        "ready": ready,
        "coherent": coherent,
        "reason": "COHERENT" if coherent else ("INSUFFICIENT_ASSETS" if not ready else "MIXED_BREADTH"),
        "direction": direction,
        "assets": len(returns),
        "up": ups,
        "down": downs,
        "neutral": neutral,
        "consensus_share": share,
        "move_threshold_pct": move_threshold,
        "min_assets": min_assets,
        "min_consensus": min_consensus,
        "as_of_4h": str(max(as_of_values)) if as_of_values else None,
    }


def validate_signal(signal):
    try:
        entry, sl, tp1, tp2 = (float(signal[k]) for k in ("entry", "stop_loss", "tp1", "tp2"))
        if not all(math.isfinite(v) and v > 0 for v in (entry, sl, tp1, tp2)):
            return "INVALID_PRICES"
        long = signal["direction"] == "LONG"
        if signal["direction"] not in ("LONG", "SHORT"):
            return "INVALID_DIRECTION"
        if not (sl < entry < tp1 < tp2 if long else tp2 < tp1 < entry < sl):
            return "INVALID_LEVEL_ORDER"
        risk = abs(entry - sl)
        if abs(tp1 - entry) / risk + 1e-9 < config.SFP_MIN_RR_TARGET_1:
            return "TP1_BELOW_MINIMUM"
        if abs(tp2 - entry) / risk + 1e-9 < config.SFP_MIN_RR_TARGET_2:
            return "TP2_BELOW_MINIMUM"
    except (KeyError, TypeError, ValueError):
        return "INVALID_SIGNAL"
    if config.REQUIRE_PRO_TREND_AAA:
        expected = "BULLISH" if long else "BEARISH"
        if signal.get("htf_trend") != expected or not signal.get("grade", "").startswith("AAA"):
            return "HTF_TREND_REQUIRED"
    if str(signal.get("strategy", "")).startswith("SFP"):
        if config.REQUIRE_STRUCTURAL_BREAKER and not signal.get("breaker_confirmed"):
            return "BREAKER_REQUIRED"
        if config.USE_IFVG_ENTRY and not signal.get("ifvg_confirmed"):
            return "IFVG_REQUIRED"
        if config.USE_IFVG_ENTRY and signal.get("entry_source") != "FVG_50_CE":
            return "IFVG_ENTRY_REQUIRED"
    return None


def currency_legs(symbol):
    clean = symbol.replace("/", "").upper()
    currencies = {"USD", "EUR", "GBP", "JPY", "CHF", "CAD", "AUD", "NZD"}
    return {clean[:3], clean[3:]} if len(clean) == 6 and clean[:3] in currencies and clean[3:] in currencies else {clean}


def orb_daily_key(symbol, now):
    day = pd.Timestamp(utc_time(now)).tz_convert('Europe/London').date()
    return f"ORB_DAY:{symbol.replace('/', '').replace('-', '').upper()}:{day}"


def orb_daily_attempt_used(symbol, now, history, trades):
    """An accepted ORB limit consumes the day, regardless of fill/direction."""
    key = orb_daily_key(symbol, now)
    if key in history:
        at = history[key].get('timestamp')
        if at is not None and float(at) <= utc_time(now).timestamp():
            return True
    for trade in trades:
        if not str(trade.get('strategy', '')).startswith('ORB'):
            continue
        at = trade.get('opened_at')
        if at and utc_time(at, legacy_local=True) <= utc_time(now) and orb_daily_key(trade.get('symbol', ''), utc_time(at, legacy_local=True)) == key:
            return True
    for record in history.values():
        signal = record.get('signal') or {}
        if not str(signal.get('strategy', '')).startswith('ORB'):
            continue
        stamp = record.get('timestamp')
        if stamp is None:
            continue
        at = pd.Timestamp(float(stamp), unit='s', tz='UTC')
        if at <= utc_time(now) and orb_daily_key(signal.get('symbol', ''), at) == key:
            return True
    return False


def risk_rejection(closed, active, symbol, risk_multiplier, now=None, direction=None, *, live_binance=False):
    now = utc_time(now or datetime.now(timezone.utc))
    day = now.astimezone(TRT).date()
    scope_binance_live = bool(live_binance and config.is_crypto(symbol))
    if getattr(config, "ENABLE_DAILY_RISK_BRAKES", False):
        today = sorted((t for t in closed if t.get("close_reason") not in NO_FILL_REASONS
                        and (not scope_binance_live or t.get("binance_executed") is True)
                        and utc_time(t["closed_at"], legacy_local=True) <= now
                        and utc_time(t["closed_at"], legacy_local=True).astimezone(TRT).date() == day),
                       key=lambda t: utc_time(t["closed_at"], legacy_local=True))
        # Use unweighted R conservatively, including legacy trades without a sizing record.
        if config.MAX_DAILY_LOSS_R > 0 and sum(float(t.get("net_r", t.get("r_result", 0))) for t in today) <= -config.MAX_DAILY_LOSS_R:
            return "DAILY_LOSS_LIMIT"
        streak = 0
        for t in reversed(today):
            if t.get("close_reason") != "STOP_LOSS":
                break
            streak += 1
        if config.MAX_CONSECUTIVE_STOPS > 0 and streak >= config.MAX_CONSECUTIVE_STOPS:
            return "CONSECUTIVE_STOP_LIMIT"
    live = [
        t for t in active
        if t.get("status") in {
            "PENDING_LIMIT", "OPEN", "TP1_HIT", "TRAILING_ACTIVE",
            "ORPHAN_MANAGED", "CLOSE_PENDING", "EXIT_UNCONFIRMED",
        }
    ]
    gap_scope = [
        t for t in live
        if (
            t.get("binance_executed") is True
            or config.is_crypto(t.get("symbol", ""))
            or (not scope_binance_live and not config.is_crypto(symbol))
        )
    ]
    if any(t.get("tracking_gap_at") for t in gap_scope):
        return "UNRESOLVED_TRACKING_GAP"
    if any(
        t.get("status") in {"ORPHAN_MANAGED", "CLOSE_PENDING", "EXIT_UNCONFIRMED"} or t.get("sl_repair_pending")
        for t in gap_scope
    ):
        return "LIVE_POSITION_SAFETY_LOCK"
    if not math.isfinite(risk_multiplier) or not 0 < risk_multiplier <= 1:
        return "INVALID_RISK_MULTIPLIER"
    # --- KRIPTO KORELASYON VE SEPET RISKI KALKANI ---
    if config.is_crypto(symbol):
        # Sadece borsada gercekten acilmis (veya backtest/golge) kripto islemleri kota tuketir; Binance'in reddettigi islemler yer kaplamaz
        # 1. Mutlak Toplam Kripto Limiti (BE'dekiler dahil maks 5)
        crypto_all = [t for t in live if config.is_crypto(t.get("symbol", "")) and t.get("binance_executed") is not False]
        if len(crypto_all) >= getattr(config, "MAX_TOTAL_CRYPTO_TRADES", 3):
            return "CRYPTO_TOTAL_EXPOSURE_LIMIT"

        # 2. Risk Tasiyan Aktif Kripto Limiti (Stopu henuz BE'ye cekilmemis maks 3)
        crypto_risk = [t for t in crypto_all if t.get("status") in {"PENDING_LIMIT", "OPEN"}]
        if len(crypto_risk) >= getattr(config, "MAX_ACTIVE_CRYPTO_TRADES", 2):
            return "CRYPTO_BASKET_CAPACITY_LIMIT"

        # 3. Yonsel Korelasyon Limiti (Ayni yonde maks 2 SHORT veya 2 LONG)
        if direction:
            dir_upper = direction.upper()
            same_dir = [t for t in crypto_risk if t.get("direction", "").upper() == dir_upper]
            if len(same_dir) >= getattr(config, "MAX_CRYPTO_SAME_DIRECTION", 2):
                return "CRYPTO_CORRELATION_DIRECTION_LIMIT"

    def exposure(t):
        if config.is_crypto(t.get("symbol", "")) and t.get("binance_executed") is False:
            return 0.0
        if scope_binance_live:
            if t.get("binance_executed") is not True:
                return 0.0
            if t.get("status") in {"TP1_HIT", "TRAILING_ACTIVE"}:
                return 0.0
        return float(t.get("risk_multiplier", 1.0))
    max_open_risk_r = (
        max(float(config.MAX_OPEN_RISK_R), float(getattr(config, "MAX_ACTIVE_CRYPTO_TRADES", 4)))
        if scope_binance_live
        else float(config.MAX_OPEN_RISK_R)
    )
    if sum(exposure(t) for t in live) + risk_multiplier > max_open_risk_r:
        return "PORTFOLIO_RISK_LIMIT"
    legs = currency_legs(symbol)
    for leg in legs:
        if sum(exposure(t) for t in live if leg in currency_legs(t["symbol"])) + risk_multiplier > config.MAX_CURRENCY_RISK_R:
            return "CURRENCY_RISK_LIMIT"
    return None
