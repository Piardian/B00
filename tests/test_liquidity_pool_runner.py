from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import numpy as np
import pandas as pd
import pytest

from sfp_orb_engine import outcome_tracker as ot_mod
from sfp_orb_engine.binance_executor import BinanceExecutor
from sfp_orb_engine.config import SFP_RR_TARGET_2, TP1_CLOSE_RATIO, TP2_CLOSE_RATIO, TP2_RUNNER_RATIO
from sfp_orb_engine.liquidity_pools import (
    detect_15m_swings,
    latest_confirmed_15m_swing_sl,
    resolve_15m_tp2_liquidity_target,
)
from sfp_orb_engine.outcome_tracker import OutcomeTracker
from sfp_orb_engine.sfp_detector import SFPDetector


def _make_15m_df(bars: list[dict], start_utc: str = "2026-11-10T00:00:00Z") -> pd.DataFrame:
    t0 = pd.Timestamp(start_utc)
    rows = []
    for idx, b in enumerate(bars):
        dt = t0 + pd.Timedelta(minutes=15 * idx)
        rows.append(
            {
                "datetime": dt,
                "open": float(b.get("open", b["close"])),
                "high": float(b["high"]),
                "low": float(b["low"]),
                "close": float(b["close"]),
                "volume": float(b.get("volume", 1000.0)),
            }
        )
    return pd.DataFrame(rows)


def test_resolve_15m_tp2_prefers_untaken_eqh_and_excludes_future_bars():
    # Build 26 closed 15m bars with flat baseline around 99.0 - 99.8, then:
    # - swept high at bar 4 (104.5, later swept at bar 12 with 104.7 -> must NOT be chosen)
    # - valid Swing High at bar 8 (102.4 -> ~2.4R)
    # - untaken EQH pair at bars 14 & 20 (~103.50 & ~103.55 -> ~3.5R, priority 1!)
    # - bars 26..30 (future) form a closer fake EQH at 102.1 -> must NEVER be seen at end_idx=25
    bars = []
    for i in range(32):
        hi, lo, cl = 99.6, 98.8, 99.2
        if i == 4:
            hi, cl = 104.5, 99.4
        elif i == 8:
            hi, cl = 102.4, 99.3
        elif i == 11:
            hi, cl = 104.8, 99.5  # sweeps bar 4 (and leaves i=12,13 as baseline before i=14 EQH)
        elif i == 15:
            hi, cl = 103.50, 99.4
        elif i == 20:
            hi, cl = 103.55, 99.5  # pairs with bar 15 as EQH_15M (~3.55R)
        elif i in (27, 30):
            hi, cl = 102.1, 99.4   # future bars only
        bars.append({"high": hi, "low": lo, "close": cl, "open": cl - 0.1})

    df_full = _make_15m_df(bars)
    df_closed = df_full.iloc[:26].reset_index(drop=True)  # up to bar 25

    res = resolve_15m_tp2_liquidity_target(
        direction="LONG",
        entry=100.0,
        risk=1.0,
        atr=0.4,
        curr_close=100.2,
        symbol="SUI/USD",
        df_15m=df_closed,
    )

    assert res["tp1"] == pytest.approx(101.0)
    assert res["tp2_source"] == "LIQUIDITY_POOL_15M"
    assert res["tp2_pool_type"] == "EQH_15M"
    assert res["tp2_timeframe"] == "15m"
    assert 103.4 <= res["tp2"] <= 103.6
    assert res["tp2"] != pytest.approx(102.1)

    # Confirm future swings at bars 27 & 30 are only visible once bars >= right=2 close after them
    sw_early = detect_15m_swings(df_full, end_idx=25)
    assert all(s["index"] <= 23 for s in sw_early["highs"])


def test_resolve_15m_tp2_falls_back_to_3r_when_no_pool_in_range():
    bars = [{"high": 100.2, "low": 99.4, "close": 99.8, "open": 99.7} for _ in range(20)]
    df_15m = _make_15m_df(bars)

    res = resolve_15m_tp2_liquidity_target(
        direction="LONG",
        entry=100.0,
        risk=1.0,
        atr=0.3,
        curr_close=100.1,
        symbol="AVAX/USD",
        df_15m=df_15m,
    )

    assert res["tp2_source"] == "STANDARD_RR_FALLBACK"
    assert res["tp2"] == pytest.approx(100.0 + SFP_RR_TARGET_2)
    assert res["rr_ratio"] == pytest.approx(SFP_RR_TARGET_2)
    assert res["tp2_pool_type"] is None


def test_sfp_detector_find_magnetic_targets_anchors_to_15m_pool():
    bars = []
    for i in range(24):
        hi, lo, cl = 99.5, 98.7, 99.1
        if i == 6 or i == 14:
            hi, cl = 104.0, 99.2
        bars.append({"high": hi, "low": lo, "close": cl, "open": 99.0})
    df_15m = _make_15m_df(bars)

    detector = SFPDetector()
    targets = detector._find_magnetic_targets(
        direction="LONG",
        entry=100.0,
        risk=1.0,
        atr=0.4,
        pools_data={},
        curr_close=100.2,
        symbol="BTC/USD",
        df_15m=df_15m,
    )

    assert targets["tp2_source"] == "LIQUIDITY_POOL_15M"
    assert targets["tp2_pool_type"] == "EQH_15M"
    assert 103.8 <= targets["tp2"] <= 104.05


def test_outcome_tracker_waits_for_tp2_then_runs_hybrid_trailing(tmp_path, monkeypatch):
    monkeypatch.setattr(ot_mod, "ACTIVE_TRADES_FILE", tmp_path / "active_trades.json")
    monkeypatch.setattr(ot_mod, "CLOSED_LEDGER_FILE", tmp_path / "trade_ledger.json")
    monkeypatch.setattr(ot_mod, "NOTIFY_TRADE_LIFECYCLE", False)

    tracker = OutcomeTracker(enable_binance_executor=False)
    tracker.active_trades = []
    tracker.closed_trades = []

    opened_at = datetime.now(timezone.utc) - timedelta(hours=3)
    trade = {
        "id": "EURUSD_POOL_1",
        "symbol": "EUR/USD",
        "strategy": "SFP",
        "direction": "LONG",
        "grade": "A",
        "entry": 100.0,
        "original_sl": 99.0,
        "current_sl": 99.0,
        "tp1": 101.0,
        "tp2": 103.5,
        "tp1_r": 1.0,
        "risk_pips": 1.0,
        "risk_multiplier": 1.0,
        "rr_ratio": 3.5,
        "tp2_source": "LIQUIDITY_POOL_15M",
        "tp2_pool_type": "EQH_15M",
        "tp2_timeframe": "15m",
        "trailing_mode": "POST_TP2_RUNNER",
        "tp2_partial_hit": False,
        "is_limit": False,
        "status": "OPEN",
        "opened_at": opened_at.isoformat(),
        "last_processed_bar": (opened_at - timedelta(minutes=1)).isoformat(),
    }
    tracker.active_trades.append(trade)

    t1 = opened_at
    # Bar 1: TP1 (+1.0R) hit -> BE only
    tracker.check_trade_progress("EUR/USD", {
        "datetime": t1, "open": 100.2, "high": 101.2, "low": 100.1, "close": 101.0,
    })
    assert trade["status"] == "TP1_HIT"
    assert trade["current_sl"] == pytest.approx(100.0)

    # Bar 2: Price pushes to +1.8R -> MUST NOT trigger legacy +1.5R -> +0.75R trailing!
    t2 = t1 + timedelta(minutes=1)
    tracker.check_trade_progress("EUR/USD", {
        "datetime": t2, "open": 101.0, "high": 101.8, "low": 100.9, "close": 101.7,
    })
    assert trade["status"] == "TP1_HIT"
    assert trade["current_sl"] == pytest.approx(100.0)
    assert not trade.get("tp2_partial_hit")

    # Build 15m df containing a confirmed higher swing low at 102.9 (untaken by subsequent bars!)
    df15_bars = []
    for idx in range(12):
        lo = 100.5 if idx < 5 else (102.9 if idx == 7 else 103.3)
        hi = 103.8
        cl = 103.5
        df15_bars.append({"open": 103.4, "high": hi, "low": lo, "close": cl})
    df_15m = _make_15m_df(df15_bars)

    # Verify helper sees that confirmed 15m structural swing low
    struct_sl = latest_confirmed_15m_swing_sl(df_15m, "LONG", entry=100.0, risk=1.0, current_close=103.6, atr_15m=0.2)
    assert struct_sl is not None and struct_sl > 102.8

    # Bar 3: TP2 (103.5) hit -> 30% closed at TP2, 20% Runner enters TRAILING_ACTIVE
    t3 = t2 + timedelta(minutes=1)
    tracker.check_trade_progress(
        "EUR/USD",
        {"datetime": t3, "open": 101.8, "high": 103.6, "low": 101.7, "close": 103.55},
        df_15m=df_15m,
    )
    assert trade["status"] == "TRAILING_ACTIVE"
    assert trade["tp2_partial_hit"] is True
    assert trade["tp1_realized_share"] == pytest.approx(TP1_CLOSE_RATIO)
    assert trade["tp2_realized_share"] == pytest.approx(TP2_CLOSE_RATIO)
    assert trade["runner_realized_share"] == pytest.approx(TP2_RUNNER_RATIO)
    # peak=103.6 -> lock=2.85, structural ~102.88 -> SL around ~102.88 (>= +2.85R)
    locked_sl = trade["current_sl"]
    assert locked_sl >= 102.85

    # Bar 4: Runner rises to 105.0 -> SL ratchets up monotonically to ~104.25 (+4.25R)
    t4 = t3 + timedelta(minutes=1)
    tracker.check_trade_progress(
        "EUR/USD",
        {"datetime": t4, "open": 103.6, "high": 105.0, "low": 103.5, "close": 104.8},
        df_15m=df_15m,
    )
    assert trade["current_sl"] >= 104.20
    ratcheted_sl = trade["current_sl"]

    # Bar 5: Pullback hits trailing stop -> trade closes as TRAILING_STOP with 50/30/20 weighted R
    t5 = t4 + timedelta(minutes=1)
    tracker.check_trade_progress(
        "EUR/USD",
        {"datetime": t5, "open": 104.6, "high": 104.7, "low": ratcheted_sl - 0.1, "close": ratcheted_sl},
        df_15m=df_15m,
    )
    assert len(tracker.active_trades) == 0
    assert len(tracker.closed_trades) == 1
    closed = tracker.closed_trades[0]
    assert closed["close_reason"] == "TRAILING_STOP"
    expected_gross = 0.50 * 1.0 + 0.30 * 3.5 + 0.20 * (ratcheted_sl - 100.0)
    assert closed["gross_r"] == pytest.approx(expected_gross, abs=1e-4)


def test_binance_executor_reanchor_tp2_pool_and_split_guard(tmp_path):
    ex = BinanceExecutor()
    ex.notifier = MagicMock()
    ex.live_trading = True
    ex.api_key = "k" * 16
    ex.api_secret = "s" * 16
    ex.symbol_filters["SUIUSDT"] = {
        "tick_size": 0.0001,
        "tick_size_str": "0.0001",
        "step_size": 0.1,
        "step_size_str": "0.1",
        "min_qty": 0.1,
        "min_notional": 5.0,
    }

    # Slippage preserves anchored LIQUIDITY_POOL_15M price when remaining R >= 2.0
    t1, t2 = ex._reanchor_tp_levels(
        direction="LONG",
        actual_entry=100.1,
        actual_sl=99.0,
        orig_entry=100.0,
        orig_sl=99.0,
        orig_tp1=101.0,
        orig_tp2=103.5,
        tp2_source="LIQUIDITY_POOL_15M",
    )
    assert t1 == pytest.approx(101.2)
    assert t2 == pytest.approx(103.5)

    # Without pool source, _reanchor_tp_levels scales proportionally as before
    _, t2_std = ex._reanchor_tp_levels(
        direction="LONG",
        actual_entry=100.1,
        actual_sl=99.0,
        orig_entry=100.0,
        orig_sl=99.0,
        orig_tp1=101.0,
        orig_tp2=103.0,
        tp2_source=None,
    )
    assert t2_std == pytest.approx(103.4)

    # Large enough position splits 30% TP2 / 20% Runner (>= 5 USDT notional each)
    ok_split = ex.compute_tp2_split("SUIUSDT", rem_pos=50.0, initial_qty=100.0, scaled_tp2_price=1.0)
    assert ok_split["can_split"] is True
    assert ok_split["tp2_qty"] == pytest.approx(30.0)
    assert ok_split["runner_qty"] == pytest.approx(20.0)

    # Tiny position where 20% runner notional < 5 USDT skips TP2 split (full runner)
    small_split = ex.compute_tp2_split("SUIUSDT", rem_pos=10.0, initial_qty=20.0, scaled_tp2_price=1.0)
    assert small_split["can_split"] is False
    assert small_split["tp2_qty"] == 0.0
    assert small_split["runner_qty"] == pytest.approx(10.0)

    # Verify get_recent_exit_summary keeps _TP1 separate from _TP2
    ex.orders = []
    ex._request = MagicMock(side_effect=[
        [
            {"orderId": 1, "side": "BUY", "status": "FILLED", "executedQty": "100", "avgPrice": "1.0", "clientOrderId": "BEG_ENT", "time": 1000, "updateTime": 1001},
            {"orderId": 2, "side": "SELL", "type": "LIMIT", "reduceOnly": True, "status": "FILLED", "executedQty": "50", "avgPrice": "1.05", "clientOrderId": "BEG_TP1", "updateTime": 2000},
            {"orderId": 3, "side": "SELL", "type": "LIMIT", "reduceOnly": True, "status": "FILLED", "executedQty": "30", "avgPrice": "1.15", "clientOrderId": "BEG_TP2_123", "updateTime": 3000},
            {"orderId": 4, "side": "SELL", "type": "STOP_MARKET", "reduceOnly": True, "status": "FILLED", "executedQty": "20", "avgPrice": "1.20", "clientOrderId": "BEG_SL", "updateTime": 4000},
        ],
        [],
    ])
    summary = ex.get_recent_exit_summary("SUIUSDT", "SELL", min_time_ms=500)
    assert summary["tp1_order"]["orderId"] == 2
    assert summary["tp2_order"]["orderId"] == 3
    assert summary["final_order"]["orderId"] == 4


def test_reconcile_tp2_partial_fill_activates_trailing_and_stops_re_placing_tp2(tmp_path, monkeypatch):
    monkeypatch.setattr(ot_mod, "ACTIVE_TRADES_FILE", tmp_path / "active_trades.json")
    monkeypatch.setattr(ot_mod, "CLOSED_LEDGER_FILE", tmp_path / "trade_ledger.json")
    monkeypatch.setattr(ot_mod, "NOTIFY_TRADE_LIFECYCLE", False)

    ex = MagicMock()
    ex.live_trading = True
    ex.is_configured.return_value = True
    ex.map_symbol.return_value = ("SUI/USDT", 1.0)
    ex.map_symbol.side_effect = None
    ex.map_symbol.return_value = ("SUIUSDT", 1.0)
    ex.get_all_positions_map.return_value = {"SUIUSDT": 20.0}
    ex.has_active_stop_loss.return_value = True
    ex.get_futures_market_price.return_value = 1.15
    ex.get_recent_exit_summary.return_value = {
        "tp1_order": {"orderId": 2, "executedQty": "50", "avgPrice": "1.05", "clientOrderId": "T1_TP1", "updateTime": 2000},
        "tp2_order": {"orderId": 3, "executedQty": "30", "avgPrice": "1.15", "clientOrderId": "T1_TP2_9", "updateTime": 3000},
        "final_order": {"orderId": 3, "executedQty": "30", "avgPrice": "1.15", "clientOrderId": "T1_TP2_9", "updateTime": 3000},
    }
    ex.sync_outcome_event.return_value = True

    tracker = OutcomeTracker(notifier=MagicMock(), enable_binance_executor=False)
    tracker.binance_executor = ex
    tracker.closed_trades = []
    trade = {
        "id": "SUI_LIVE_1",
        "symbol": "SUI/USD",
        "direction": "LONG",
        "status": "TP1_HIT",
        "entry": 1.0,
        "original_sl": 0.95,
        "current_sl": 1.0,
        "tp1": 1.05,
        "tp2": 1.15,
        "tp1_r": 1.0,
        "rr_ratio": 3.0,
        "initial_quantity": 100.0,
        "planned_quantity": 100.0,
        "filled_quantity": 100.0,
        "quantity": 50.0,
        "binance_executed": True,
        "trailing_mode": "POST_TP2_RUNNER",
        "tp2_partial_mode": True,
        "tp2_partial_hit": False,
        "tp1_realized_share": 0.50,
        "tp1_hit_at": "2026-11-10T01:00:00+00:00",
        "opened_at": "2026-11-10T00:00:00+00:00",
    }
    tracker.active_trades = [trade]

    events = tracker.reconcile_with_binance()
    assert any(ev["action"] == "TP2_PARTIAL_TRAILING_ACTIVE" for ev in events)
    assert trade["status"] == "TRAILING_ACTIVE"
    assert trade["tp2_partial_hit"] is True
    assert trade["tp2_realized_share"] == pytest.approx(0.30)
    assert trade["runner_realized_share"] == pytest.approx(0.20)
    # peak=1.15 (3.0R), buffer 0.75 -> +2.25R -> SL = 1.0 + 2.25*0.05 = 1.1125
    assert trade["current_sl"] >= 1.11
    ex.sync_outcome_event.assert_called_once()
    assert ex.sync_outcome_event.call_args[0][0] == "EVENT_TRAILING_SL"

    # Real BinanceExecutor guard: never re-places TP2 limit once TRAILING_ACTIVE + POST_TP2_RUNNER
    real_ex = BinanceExecutor()
    real_ex.notifier = MagicMock()
    real_ex.live_trading = True
    real_ex.api_key = "k" * 16
    real_ex.api_secret = "s" * 16
    real_ex._request = MagicMock()
    assert real_ex.ensure_take_profit_orders(trade, 20.0, stage="TP2") is True
    real_ex._request.assert_not_called()


def test_confirmed_sfp_and_orb_detectors_attach_15m_liquidity_pool_tp2(monkeypatch):
    from sfp_orb_engine import config
    from sfp_orb_engine.execution_policy import validate_signal
    from sfp_orb_engine.orb_detector import ORBDetector

    monkeypatch.setattr(config, "REQUIRE_STRUCTURAL_BREAKER", True)
    monkeypatch.setattr(config, "USE_IFVG_ENTRY", True)
    monkeypatch.setattr(config, "REQUIRE_PRO_TREND_AAA", True)

    # 1. _detect_confirmed_sfp LONG setup + prior untaken 15m Swing High in [2.0R, 5.0R]
    # Start at 06:00Z so SWING_HIGH_15M is isolated cleanly without Asia H/L masking it
    sfp_bars = []
    t_sfp0 = pd.Timestamp("2026-11-10T06:00:00Z")
    t0 = pd.Timestamp("2026-11-10T00:00:00Z")
    for idx in range(40):
        op, hi, lo, cl = 10.00, 10.05, 9.95, 10.00
        if idx == 5:
            lo = 9.90  # swept low pivot
        elif idx == 10:
            hi, cl = 10.90, 10.02  # 15m swing high pool (~3.18R above 10.035)
        elif idx == 35:
            op, cl, hi, lo = 10.07, 10.07, 10.10, 10.05
        elif idx == 37:
            op, cl, hi, lo = 10.01, 10.00, 10.02, 9.99
        elif idx == 38:
            op, cl, hi, lo = 9.98, 10.01, 10.03, 9.80
        elif idx == 39:
            op, cl, hi, lo = 10.04, 10.10, 10.12, 10.02
        sfp_bars.append({
            "datetime": t_sfp0 + pd.Timedelta(minutes=15 * idx),
            "open": op, "high": hi, "low": lo, "close": cl, "volume": 100.0,
        })
    sfp_df = pd.DataFrame(sfp_bars)
    det = SFPDetector()
    monkeypatch.setattr(
        det,
        "find_pivots_and_pools",
        lambda f: {"pdl": {"price": 9.90, "pool_type": "PDL", "pool_label": "previous day"}, "pdh": None},
    )
    res_sfp = det._detect_confirmed_sfp(sfp_df, "EUR/USD", "BULLISH")
    assert res_sfp is not None
    assert res_sfp["tp2_source"] == "LIQUIDITY_POOL_15M"
    assert res_sfp["tp2_timeframe"] == "15m"
    assert res_sfp["tp2_pool_type"] == "SWING_HIGH_15M"
    assert validate_signal(res_sfp) is None

    # 2. ORBDetector.detect_orb LONG breakout + active 15m swing high / Asia pool in [2.0R, 5.0R]
    # Use summer BST date 2026-06-16 (London open 07:00 UTC): 00:00..07:15 (30 bars of 15m)
    t_orb0 = pd.Timestamp("2026-06-16T00:00:00Z")
    orb_bars = []
    for idx in range(30):
        dt = t_orb0 + pd.Timedelta(minutes=15 * idx)
        op, hi, lo, cl, vol = 100.0, 100.2, 99.8, 100.0, 1000.0
        if idx == 16:  # 04:00 UTC untaken Asia Swing High at 101.1 (~3.0R above entry=100.35, mid=100.10, risk=0.25)
            hi, cl = 101.1, 100.1
        elif idx == 28:  # 07:00 UTC London ORB bar
            op, hi, lo, cl, vol = 100.0, 100.3, 99.9, 100.2, 1000.0
        elif idx == 29:  # 07:15 UTC breakout bar
            op, hi, lo, cl, vol = 100.22, 100.40, 100.18, 100.35, 3500.0
        orb_bars.append({"datetime": dt, "open": op, "high": hi, "low": lo, "close": cl, "volume": vol})
    orb_df = pd.DataFrame(orb_bars)

    # Provide >= 20 days of 1h candles ending before 2026-06-16 with ~5.0 daily ATR so Asia range (1.3) passes 0.70 ratio
    h_start = pd.Timestamp("2026-05-20T00:00:00Z")
    h_rows = []
    cur = h_start
    while cur < pd.Timestamp("2026-06-16T07:00:00Z"):
        h_rows.append({
            "datetime": cur,
            "open": 100.0,
            "high": 103.0 if cur.hour == 12 else 100.5,
            "low": 98.0 if cur.hour == 12 else 99.5,
            "close": 100.0,
            "volume": 1000.0,
        })
        cur += pd.Timedelta(hours=1)
    hourly_df = pd.DataFrame(h_rows)

    orb_res = ORBDetector().detect_orb(
        orb_df,
        "EUR/USD",
        hourly_history=hourly_df,
        as_of=pd.Timestamp("2026-06-16T07:30:00Z"),
    )
    assert orb_res is not None
    assert orb_res["strategy"] == "ORB_SESSION_BREAKOUT"
    assert orb_res["tp2_source"] == "LIQUIDITY_POOL_15M"
    assert orb_res["tp2_timeframe"] == "15m"
    assert orb_res["tp2_pool_type"] in ("ASIAN_HIGH", "SWING_HIGH_15M", "EQH_15M", "PDH")
    assert validate_signal({**orb_res, "htf_trend": "BULLISH", "grade": "AAA+"}) is None


def test_stale_market_signal_dropped_and_futures_klines_preferred():
    from sfp_orb_engine.engine import BegonyaEngine
    from sfp_orb_engine.data_provider import MarketDataProvider

    # 1. Delayed 15m MARKET signal (>20 min from bar open = >5 min post-close) must drop cleanly
    engine = BegonyaEngine.__new__(BegonyaEngine)
    telemetry_events = []
    engine._log_telemetry = lambda ev, payload: telemetry_events.append((ev, payload))
    engine.diagnostics = None
    engine.outcome_tracker = MagicMock()
    engine.outcome_tracker.has_active_trade.return_value = False
    engine.macro_client = MagicMock()
    engine.signal_history = {}

    now_utc = pd.Timestamp.utcnow().tz_localize("UTC") if pd.Timestamp.utcnow().tzinfo is None else pd.Timestamp.utcnow()
    stale_bar_open = (now_utc - pd.Timedelta(minutes=26)).isoformat()
    stale_sig = {
        "symbol": "SUI/USD",
        "strategy": "SFP_VOLUME_ANOMALY",
        "direction": "SHORT",
        "grade": "AAA (FVG Teyitli)",
        "htf_trend": "BEARISH",
        "trend_alignment": "PRO_TREND",
        "breaker_confirmed": True,
        "ifvg_confirmed": True,
        "entry_source": "FVG_50_CE",
        "entry": 0.7231,
        "stop_loss": 0.73346,
        "tp1": 0.71274,
        "tp2": 0.69202,
        "risk_pips": 0.01036,
        "is_limit": False,
        "datetime": stale_bar_open,
    }
    engine._process_candidate(pd.DataFrame(), stale_sig)
    assert any(ev == "STALE_SIGNAL_DROPPED" and pl["symbol"] == "SUI/USD" for ev, pl in telemetry_events)
    engine.macro_client.evaluate_gate.assert_not_called()
    engine.outcome_tracker.register_trade.assert_not_called()

    # Fresh 15m MARKET signal (~16 min from bar open = ~1 min post-close) passes freshness check
    telemetry_events.clear()
    engine.macro_client.evaluate_gate.return_value = {"allowed": False, "reason": "TEST_STOP"}
    fresh_sig = dict(stale_sig, datetime=(now_utc - pd.Timedelta(minutes=16)).isoformat())
    engine._process_candidate(pd.DataFrame(), fresh_sig)
    assert not any(ev == "STALE_SIGNAL_DROPPED" for ev, _ in telemetry_events)
    engine.macro_client.evaluate_gate.assert_called_once()

    # 2. _fetch_binance prefers fapi Futures klines and handles 1000* contract scaling
    provider = MarketDataProvider()
    requested_urls = []

    class FakeResp:
        def __init__(self, code, data):
            self.status_code = code
            self._data = data

        def json(self):
            return self._data

    class FakeSession:
        def get(self, url, timeout=5):
            requested_urls.append(url)
            if "fapi.binance.com" in url and "symbol=1000PEPEUSDT" in url:
                return FakeResp(200, [[1700000000000, "0.010", "0.012", "0.009", "0.011", "5000.0"]])
            if "fapi.binance.com" in url and "symbol=SUIUSDT" in url:
                return FakeResp(200, [[1700000000000, "0.720", "0.730", "0.710", "0.723", "1000.0"]])
            return FakeResp(400, {"code": -1121})

    provider._get_session = lambda: FakeSession()

    df_sui = provider._fetch_binance("SUIUSD", "15m", 10)
    assert df_sui is not None and df_sui["close"].iloc[-1] == pytest.approx(0.723)
    assert "fapi.binance.com/fapi/v1/klines?symbol=SUIUSDT" in requested_urls[0]

    df_pepe = provider._fetch_binance("PEPEUSD", "15m", 10)
    assert df_pepe is not None and df_pepe["close"].iloc[-1] == pytest.approx(0.011 / 1000.0)
    assert any("symbol=1000PEPEUSDT" in u for u in requested_urls)


def test_crypto_min_sl_floor_and_efficient_sizing():
    from sfp_orb_engine.entry_mechanics import calculate_ce_entry
    from sfp_orb_engine.config import CRYPTO_MIN_SL_PCT

    # Tight 0.606% LTC-style sweep widens to 0.85% minimum floor for crypto CLOSE entries
    ce_crypto = calculate_ce_entry(
        direction="SHORT",
        peak_or_valley=44.75,
        trigger_price=44.60,
        close_price=44.52,
        atr=0.20,
        sl_buffer_atr=0.20,
        entry_model="CLOSE",
        tp1_r=1.0,
        tp2_r=3.0,
        min_sl_pct=CRYPTO_MIN_SL_PCT,
    )
    assert ce_crypto["risk_distance"] / ce_crypto["entry_price"] == pytest.approx(CRYPTO_MIN_SL_PCT, abs=1e-5)
    assert ce_crypto["stop_loss"] == pytest.approx(44.52 * (1.0 + CRYPTO_MIN_SL_PCT), abs=1e-4)
    assert ce_crypto["tp1"] == pytest.approx(44.52 * (1.0 - CRYPTO_MIN_SL_PCT), abs=1e-4)

    # Non-crypto (min_sl_pct=0.0) keeps exact structural tight SL
    ce_fx = calculate_ce_entry(
        direction="SHORT",
        peak_or_valley=1.1010,
        trigger_price=1.1005,
        close_price=1.1000,
        atr=0.001,
        sl_buffer_atr=0.15,
        entry_model="CLOSE",
        min_sl_pct=0.0,
    )
    assert ce_fx["stop_loss"] == pytest.approx(1.10115, abs=1e-6)

    # Efficient sizing uses ~$4.90-$5.00 budget without exceeding $5.00 SL cap
    ex = BinanceExecutor()
    ex.notifier = None
    ex.live_trading = True
    ex.api_key = "k" * 16
    ex.api_secret = "s" * 16
    ex.symbol_filters["LTCUSDT"] = {
        "tick_size": 0.01,
        "tick_size_str": "0.01",
        "step_size": 0.001,
        "step_size_str": "0.001",
        "min_qty": 0.001,
        "min_notional": 5.0,
    }
    ex.leverage_brackets["LTCUSDT"] = 50
    ex.get_account_balance = lambda **kw: {
        "available_usdt": 105.0,
        "total_wallet_balance": 115.0,
        "simulated": False,
        "valid": True,
    }
    sizing = ex.calculate_sizing_and_leverage("LTCUSDT", entry=44.52, stop_loss=ce_crypto["stop_loss"], price_scale=1.0)
    assert sizing["valid"] is True
    assert 4.85 <= sizing["expected_loss_at_sl"] <= 5.0
    tp1_gross = (sizing["quantity"] / 2.0) * (ce_crypto["entry_price"] - ce_crypto["tp1"])
    est_fees = (sizing["notional"] * 0.0005) + ((sizing["notional"] / 2.0) * 0.0002)
    assert (tp1_gross - est_fees) >= 1.85


def test_detect_sfp_enforces_4h_htf_trend_veto_and_alignment(monkeypatch):
    det = SFPDetector()
    t0 = pd.Timestamp("2026-11-20T06:00:00Z")

    # Build a clean 30-bar 15m frame where 15m EMA trend is NEUTRAL
    bars = []
    for idx in range(30):
        bars.append({
            "datetime": t0 + pd.Timedelta(minutes=15 * idx),
            "open": 100.0,
            "high": 100.2,
            "low": 99.8,
            "close": 100.0,
            "volume": 100.0,
        })
    # Last bar: bullish sweep below 99.5 PDL with long lower wick & close above preceding highs
    bars[-1].update({"open": 99.9, "high": 100.5, "low": 98.5, "close": 100.3, "volume": 500.0})
    df_long = pd.DataFrame(bars)

    monkeypatch.setattr(
        det,
        "find_pivots_and_pools",
        lambda f, k=3: {
            "swing_highs": [],
            "swing_lows": [],
            "pdh": None,
            "pdl": {"price": 99.5, "pool_type": "PDL", "pool_label": "PDL", "datetime": t0},
            "asian_high": None,
            "asian_low": None,
        },
    )

    # Opposite 4H trend (BEARISH) MUST veto BULLISH SFP LONG even when 15m trend is NEUTRAL
    assert det.detect_sfp(df_long, "OP/USD", htf_trend="BEARISH") is None

    # Aligned 4H trend (BULLISH) MUST allow it with PRO_TREND & htf_trend="BULLISH"
    res_long = det.detect_sfp(df_long, "OP/USD", htf_trend="BULLISH")
    assert res_long is not None
    assert res_long["direction"] == "LONG"
    assert res_long["htf_trend"] == "BULLISH"
    assert res_long["trend_alignment"] == "PRO_TREND"

    # Mirror check: BEARISH SFP SHORT must be vetoed under 4H BULLISH and allowed under 4H BEARISH
    df_short = df_long.copy()
    df_short.loc[df_short.index[-1], ["open", "high", "low", "close"]] = [100.1, 101.5, 99.5, 99.7]
    monkeypatch.setattr(
        det,
        "find_pivots_and_pools",
        lambda f, k=3: {
            "swing_highs": [],
            "swing_lows": [],
            "pdh": {"price": 100.5, "pool_type": "PDH", "pool_label": "PDH", "datetime": t0},
            "pdl": None,
            "asian_high": None,
            "asian_low": None,
        },
    )
    assert det.detect_sfp(df_short, "OP/USD", htf_trend="BULLISH") is None
    res_short = det.detect_sfp(df_short, "OP/USD", htf_trend="BEARISH")
    assert res_short is not None
    assert res_short["direction"] == "SHORT"
    assert res_short["htf_trend"] == "BEARISH"
    assert res_short["trend_alignment"] == "PRO_TREND"




