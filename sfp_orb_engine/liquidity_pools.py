"""
🌺 Begonya 00 - 15m Likidite Havuzu Hedefleme ve Yapisal Trailing Swing Modulu
CLT (swing-bos-core) LiquidityMagnet & SessionLiquidityDetector mimarisi referans alinarak
tamamen kapanmis 15 dakikalik barlar uzerinden (sifir lookahead) aktif alinmamis likidite
havuzlarini (EQH/EQL, PDH/PDL, Asia H/L ve Aktif 15m Swing) tespit eder.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional
import pandas as pd

from .config import (
    SFP_RR_TARGET_1,
    SFP_RR_TARGET_2,
    SFP_MIN_RR_TARGET_2,
    SFP_MAX_RR_TARGET_2,
    is_crypto,
    round_price,
)

_COMMODITY_INDEX_TOKENS = (
    "XAU", "XAG", "GOLD", "SILVER", "OIL", "WTI", "BRENT",
    "NAS100", "US100", "QQQ", "SPY", "SPX", "US30", "GER40", "NDX",
)


def get_liquidity_tolerance(symbol: str, ref_price: float) -> float:
    """CLT asset-class bazli EQH/EQL kümeleme toleransi."""
    safe_ref = abs(float(ref_price or 0.0))
    if safe_ref <= 0:
        return 0.00025
    clean = str(symbol or "").upper().replace("/", "").replace("-", "")
    if is_crypto(symbol) or any(tok in clean for tok in _COMMODITY_INDEX_TOKENS):
        return safe_ref * 0.002
    if "JPY" in clean:
        return 3.5 * 0.01
    return 2.5 * 0.0001


def _find_taken_at(highs, lows, after_idx: int, end_idx: int, level: float, side: str) -> Optional[int]:
    """after_idx'ten sonraki closed barlarda seviyenin supurulup supurulmedigini kontrol eder."""
    is_high = side == "HIGH"
    for m in range(after_idx + 1, end_idx + 1):
        if is_high:
            if float(highs[m]) > level:
                return m
        else:
            if float(lows[m]) < level:
                return m
    return None


def detect_15m_swings(
    df_15m: pd.DataFrame,
    end_idx: Optional[int] = None,
    left: int = 2,
    right: int = 2,
) -> Dict[str, List[Dict[str, Any]]]:
    """
    Nedensel (causal) 5-bar CLT fraktal swing tespiti (i - left .. i + right <= end_idx).
    Gelecek mum bilgisi kesinlikle kullanilmaz; her swing sadece alinmamis (is_active) ise havuz adayi olur.
    """
    if df_15m is None or df_15m.empty:
        return {"highs": [], "lows": []}

    highs = df_15m["high"].astype(float).to_numpy()
    lows = df_15m["low"].astype(float).to_numpy()
    last_idx = (len(df_15m) - 1) if end_idx is None else min(int(end_idx), len(df_15m) - 1)
    if last_idx < left + right:
        return {"highs": [], "lows": []}

    swing_highs: List[Dict[str, Any]] = []
    swing_lows: List[Dict[str, Any]] = []

    for i in range(left, last_idx - right + 1):
        hi = float(highs[i])
        lo = float(lows[i])

        if all(hi > float(highs[i - k]) for k in range(1, left + 1)) and all(
            hi > float(highs[i + k]) for k in range(1, right + 1)
        ):
            taken_idx = _find_taken_at(highs, lows, i, last_idx, hi, "HIGH")
            swing_highs.append(
                {
                    "index": i,
                    "confirmed_at_index": i + right,
                    "price": hi,
                    "taken_at_index": taken_idx,
                    "is_active": taken_idx is None,
                    "pool_type": "SWING_HIGH_15M",
                    "pool_label": "15m Swing High",
                }
            )

        if all(lo < float(lows[i - k]) for k in range(1, left + 1)) and all(
            lo < float(lows[i + k]) for k in range(1, right + 1)
        ):
            taken_idx = _find_taken_at(highs, lows, i, last_idx, lo, "LOW")
            swing_lows.append(
                {
                    "index": i,
                    "confirmed_at_index": i + right,
                    "price": lo,
                    "taken_at_index": taken_idx,
                    "is_active": taken_idx is None,
                    "pool_type": "SWING_LOW_15M",
                    "pool_label": "15m Swing Low",
                }
            )

    return {"highs": swing_highs, "lows": swing_lows}


def find_equal_clusters_15m(
    swings: List[Dict[str, Any]],
    highs,
    lows,
    end_idx: int,
    side: str,
    symbol: str,
) -> List[Dict[str, Any]]:
    """CLT findEqualClusters esdegeri: tolerans icindeki >= 2 aktif/alinmamis esit tepe (EQH) veya dip (EQL)."""
    if len(swings) < 2:
        return []

    used = set()
    clusters: List[Dict[str, Any]] = []
    is_high = side == "HIGH"

    for i in range(len(swings)):
        anchor = swings[i]
        if anchor["index"] in used:
            continue
        members = [anchor]
        avg_px = float(anchor["price"])

        for j in range(i + 1, len(swings)):
            cand = swings[j]
            if cand["index"] in used:
                continue
            tol = get_liquidity_tolerance(symbol, avg_px)
            if abs(float(cand["price"]) - avg_px) <= tol:
                members.append(cand)
                avg_px = sum(float(m["price"]) for m in members) / len(members)

        if len(members) < 2:
            continue

        for m in members:
            used.add(m["index"])

        raw_price = (
            max(float(m["price"]) for m in members)
            if is_high
            else min(float(m["price"]) for m in members)
        )
        max_formed_idx = max(int(m["index"]) for m in members)
        taken_idx = _find_taken_at(highs, lows, max_formed_idx, end_idx, raw_price, side)
        if taken_idx is not None:
            continue

        pool_type = "EQH_15M" if is_high else "EQL_15M"
        clusters.append(
            {
                "pool_type": pool_type,
                "pool_label": f"15m {'EQH' if is_high else 'EQL'} ({len(members)}x)",
                "price": raw_price,
                "touch_count": len(members),
                "max_formed_idx": max_formed_idx,
                "priority": 1,
            }
        )

    return clusters


def find_active_session_pools_15m(df_15m: pd.DataFrame, end_idx: int) -> Dict[str, List[Dict[str, Any]]]:
    """Kapanmis 15m barlar uzerinden henuz alinmamis PDH/PDL ve Asya H/L seviyelerini cikarir."""
    res: Dict[str, List[Dict[str, Any]]] = {"highs": [], "lows": []}
    if df_15m is None or df_15m.empty or "datetime" not in df_15m.columns:
        return res

    sub = df_15m.iloc[: end_idx + 1]
    dts = pd.to_datetime(sub["datetime"], utc=True, errors="coerce")
    if dts.isna().any():
        return res

    highs = sub["high"].astype(float).to_numpy()
    lows = sub["low"].astype(float).to_numpy()
    dates = dts.dt.date.to_numpy()
    latest_date = dates[-1]
    latest_hour = int(dts.iloc[-1].hour)

    # 1. PDH / PDL (tamamlanmis bir onceki UTC gunu)
    prev_indices = [idx for idx, d in enumerate(dates) if d < latest_date]
    if prev_indices:
        prev_day = dates[prev_indices[-1]]
        prev_day_indices = [idx for idx, d in enumerate(dates) if d == prev_day]
        prev_end_idx = prev_day_indices[-1]
        pdh = float(max(highs[idx] for idx in prev_day_indices))
        pdl = float(min(lows[idx] for idx in prev_day_indices))
        if _find_taken_at(highs, lows, prev_end_idx, end_idx, pdh, "HIGH") is None:
            res["highs"].append({"pool_type": "PDH", "pool_label": "PDH", "price": pdh, "priority": 2})
        if _find_taken_at(highs, lows, prev_end_idx, end_idx, pdl, "LOW") is None:
            res["lows"].append({"pool_type": "PDL", "pool_label": "PDL", "price": pdl, "priority": 2})

    # 2. Asya High / Low (00:00 - 06:00 UTC tamamlandiktan sonra, henuz supurulmemisse)
    if latest_hour >= 6:
        hours = dts.dt.hour.to_numpy()
        asia_indices = [idx for idx in range(len(sub)) if dates[idx] == latest_date and 0 <= int(hours[idx]) < 6]
        if len(asia_indices) >= 4:
            asia_end_idx = asia_indices[-1]
            a_high = float(max(highs[idx] for idx in asia_indices))
            a_low = float(min(lows[idx] for idx in asia_indices))
            if _find_taken_at(highs, lows, asia_end_idx, end_idx, a_high, "HIGH") is None:
                res["highs"].append({"pool_type": "ASIAN_HIGH", "pool_label": "ASIAN_HIGH", "price": a_high, "priority": 2})
            if _find_taken_at(highs, lows, asia_end_idx, end_idx, a_low, "LOW") is None:
                res["lows"].append({"pool_type": "ASIAN_LOW", "pool_label": "ASIAN_LOW", "price": a_low, "priority": 2})

    return res


def _collect_legacy_dict_pools(pools_data: Optional[Dict[str, Any]], want_highs: bool) -> List[Dict[str, Any]]:
    """Yalnizca df_15m verilmediginde (veya birim test mock'larinda) pools_data sozlugunden aday toplar."""
    if not pools_data:
        return []
    out: List[Dict[str, Any]] = []
    sess_keys = ("pdh", "asian_high") if want_highs else ("pdl", "asian_low")
    for key in sess_keys:
        item = pools_data.get(key)
        if item and item.get("price"):
            out.append(
                {
                    "pool_type": key.upper(),
                    "pool_label": item.get("pool_label") or key.upper(),
                    "price": float(item["price"]),
                    "priority": 2,
                }
            )
    swing_key = "swing_highs" if want_highs else "swing_lows"
    for item in pools_data.get(swing_key, []) or []:
        if item and item.get("price"):
            out.append(
                {
                    "pool_type": item.get("pool_type") or ("SWING_HIGH_15M" if want_highs else "SWING_LOW_15M"),
                    "pool_label": item.get("pool_label") or ("15m Swing High" if want_highs else "15m Swing Low"),
                    "price": float(item["price"]),
                    "priority": 3,
                }
            )
    return out


def _safe_tp1_round(tp1: float, entry: float, safe_risk: float, is_long: bool) -> float:
    """round_price yuvarlamasinin TP1 R oranini 1.0R altina dusurmesini engeller."""
    rounded = round_price(tp1)
    r_chk = ((rounded - entry) if is_long else (entry - rounded)) / safe_risk
    if r_chk >= SFP_RR_TARGET_1:
        return rounded
    rounded6 = round(tp1, 6)
    r_chk6 = ((rounded6 - entry) if is_long else (entry - rounded6)) / safe_risk
    return rounded6 if r_chk6 >= SFP_RR_TARGET_1 else tp1


def resolve_15m_tp2_liquidity_target(
    direction: str,
    entry: float,
    risk: float,
    atr: float,
    curr_close: Optional[float] = None,
    symbol: str = "ASSET",
    df_15m: Optional[pd.DataFrame] = None,
    pools_data: Optional[Dict[str, Any]] = None,
    min_rr: float = SFP_MIN_RR_TARGET_2,
    max_rr: float = SFP_MAX_RR_TARGET_2,
    fallback_rr: float = SFP_RR_TARGET_2,
) -> Dict[str, Any]:
    """
    TP1'i daima 1.0R'de (%50 TP + BE) tutar.
    TP2 hedefini islem acilan 15m zaman dilimindeki [min_rr, max_rr] icindeki en uygun
    alinmamis karsi likidite havuzuna (oncelikle 15m EQH/EQL -> aktif PDH/PDL/Asya -> aktif 15m Swing)
    kenetler; aralikta havuz yoksa fallback_rr (3.0R) doner.
    """
    is_long = str(direction).upper() == "LONG"
    sign = 1.0 if is_long else -1.0
    safe_risk = max(float(risk), 1e-12)
    tp1 = entry + (sign * safe_risk * SFP_RR_TARGET_1)
    tp2_fallback = entry + (sign * safe_risk * fallback_rr)
    ref_close = float(curr_close) if curr_close is not None else entry
    fill_buffer = min(float(atr) * 0.05, safe_risk * 0.05) if (atr and atr > 0) else (safe_risk * 0.05)

    raw_candidates: List[Dict[str, Any]] = []
    if df_15m is not None and len(df_15m) >= 6:
        end_idx = len(df_15m) - 1
        highs = df_15m["high"].astype(float).to_numpy()
        lows = df_15m["low"].astype(float).to_numpy()
        side = "HIGH" if is_long else "LOW"
        swings = detect_15m_swings(df_15m, end_idx=end_idx, left=2, right=2)
        side_swings = swings["highs"] if is_long else swings["lows"]
        active_swings = [s for s in side_swings if s.get("is_active")]

        clusters = find_equal_clusters_15m(side_swings, highs, lows, end_idx, side, symbol)
        raw_candidates.extend(clusters)

        sess = find_active_session_pools_15m(df_15m, end_idx)
        raw_candidates.extend(sess["highs"] if is_long else sess["lows"])

        for s in active_swings:
            raw_candidates.append(
                {
                    "pool_type": s["pool_type"],
                    "pool_label": s["pool_label"],
                    "price": float(s["price"]),
                    "priority": 3,
                }
            )
    else:
        raw_candidates.extend(_collect_legacy_dict_pools(pools_data, want_highs=is_long))

    valid_candidates: List[Dict[str, Any]] = []
    for cand in raw_candidates:
        raw_px = float(cand.get("price") or 0.0)
        if raw_px <= 0:
            continue
        target_px = (raw_px - fill_buffer) if is_long else (raw_px + fill_buffer)
        ahead_of_entry_and_close = (
            (target_px > max(entry, ref_close) and target_px > tp1)
            if is_long
            else (target_px < min(entry, ref_close) and target_px < tp1)
        )
        if not ahead_of_entry_and_close:
            continue

        r_mult = ((target_px - entry) / safe_risk) if is_long else ((entry - target_px) / safe_risk)
        if min_rr - 1e-9 <= r_mult <= max_rr + 1e-9:
            valid_candidates.append(
                {
                    **cand,
                    "raw_price": raw_px,
                    "target_px": target_px,
                    "r_mult": r_mult,
                }
            )

    safe_tp1 = _safe_tp1_round(tp1, entry, safe_risk, is_long)

    if valid_candidates:
        chosen = min(valid_candidates, key=lambda c: (int(c.get("priority", 9)), float(c["r_mult"])))
        chosen_rr = round(float(chosen["r_mult"]), 2)
        return {
            "tp1": safe_tp1,
            "tp2": round_price(chosen["target_px"]),
            "tp1_r": SFP_RR_TARGET_1,
            "rr_ratio": chosen_rr,
            "tp1_note": f"Standart {SFP_RR_TARGET_1}R",
            "tp2_note": f"15m Likidite Havuzu ({chosen['pool_label']} ~{chosen_rr:.2f}R)",
            "tp2_source": "LIQUIDITY_POOL_15M",
            "tp2_pool_type": chosen["pool_type"],
            "tp2_pool_price": round_price(chosen["raw_price"]),
            "tp2_timeframe": "15m",
        }

    return {
        "tp1": safe_tp1,
        "tp2": round_price(tp2_fallback),
        "tp1_r": SFP_RR_TARGET_1,
        "rr_ratio": round(float(fallback_rr), 2),
        "tp1_note": f"Standart {SFP_RR_TARGET_1}R",
        "tp2_note": f"Standart {fallback_rr:.1f}R (15m Aktif Havuz Yok)",
        "tp2_source": "STANDARD_RR_FALLBACK",
        "tp2_pool_type": None,
        "tp2_pool_price": None,
        "tp2_timeframe": "15m",
    }


def latest_confirmed_15m_swing_sl(
    df_15m: Optional[pd.DataFrame],
    direction: str,
    entry: float,
    risk: float,
    current_close: float,
    atr_15m: float = 0.0,
) -> Optional[float]:
    """
    Trailing Stop aktifken kapanmis 15m fraktal yapisi uzerinden en guncel kar-korumali
    swing destek/direnc SL adayini dondurur (daima >= +1.0R ve guncel fiyatin gerisinde).
    """
    if df_15m is None or len(df_15m) < 6 or risk <= 0:
        return None
    is_long = str(direction).upper() == "LONG"
    swings = detect_15m_swings(df_15m, end_idx=len(df_15m) - 1, left=2, right=2)
    buf = (0.10 * float(atr_15m)) if (atr_15m and atr_15m > 0) else 0.0

    if is_long:
        min_floor = entry + risk
        cands = []
        for s in swings["lows"]:
            if not s.get("is_active"):
                continue
            cand = float(s["price"]) - buf
            if cand >= min_floor and cand < current_close:
                cands.append(cand)
        return max(cands) if cands else None

    max_ceil = entry - risk
    cands = []
    for s in swings["highs"]:
        if not s.get("is_active"):
            continue
        cand = float(s["price"]) + buf
        if cand <= max_ceil and cand > current_close:
            cands.append(cand)
    return min(cands) if cands else None
