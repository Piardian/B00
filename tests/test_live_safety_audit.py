from datetime import datetime, timezone
from unittest.mock import Mock

import pytest

from sfp_orb_engine import config
from sfp_orb_engine.binance_executor import BinanceExecutor
from sfp_orb_engine.engine import BegonyaEngine
from sfp_orb_engine.execution_policy import risk_rejection
from sfp_orb_engine.outcome_tracker import OutcomeTracker


@pytest.fixture
def isolated_executor(tmp_path, monkeypatch):
    import sfp_orb_engine.binance_executor as be_mod

    monkeypatch.setattr(be_mod, "BINANCE_ORDERS_FILE", tmp_path / "orders.json")
    monkeypatch.setattr(be_mod, "BINANCE_CACHE_FILE", tmp_path / "cache.json")
    monkeypatch.setattr(be_mod.BinanceExecutor, "_sync_server_time", lambda self: None)
    monkeypatch.setattr(be_mod.BinanceExecutor, "_load_and_cache_exchange_info", lambda self: None)
    monkeypatch.setattr(be_mod.BinanceExecutor, "_load_leverage_brackets", lambda self: None)

    ex = BinanceExecutor(api_key="x" * 24, api_secret="y" * 24, testnet=False, live_trading=True)
    ex.notifier = None
    ex.symbol_filters = {
        "BTCUSDT": {
            "tick_size": 0.1, "tick_size_str": "0.1",
            "step_size": 0.001, "step_size_str": "0.001",
            "min_qty": 0.001, "min_notional": 5.0,
        },
        "TICK5USDT": {
            "tick_size": 0.0005, "tick_size_str": "0.0005",
            "step_size": 5.0, "step_size_str": "5",
            "min_qty": 5.0, "min_notional": 5.0,
        },
        "MICROUSDT": {
            "tick_size": 1e-8, "tick_size_str": "0.00000001",
            "step_size": 1.0, "step_size_str": "1",
            "min_qty": 1.0, "min_notional": 5.0,
        },
    }
    return ex


@pytest.fixture
def isolated_tracker(tmp_path, monkeypatch, isolated_executor):
    import sfp_orb_engine.binance_executor as be_mod
    import sfp_orb_engine.outcome_tracker as ot_mod

    monkeypatch.setattr(ot_mod, "ACTIVE_TRADES_FILE", tmp_path / "active.json")
    monkeypatch.setattr(ot_mod, "CLOSED_LEDGER_FILE", tmp_path / "closed.json")
    monkeypatch.setattr(be_mod, "BinanceExecutor", lambda *a, **kw: isolated_executor)
    tracker = OutcomeTracker(notifier=Mock())
    tracker._notify_lifecycle = Mock()
    return tracker


def test_is_crypto_token_matching_and_equity_market_hours():
    assert config.is_crypto("OP/USD") is True
    assert config.is_crypto("IO/USD") is True
    assert config.is_crypto("1000PEPEUSDT") is True
    assert config.is_crypto("BTC/USD") is True
    assert config.is_crypto("SHOP/USD") is False
    assert config.is_crypto("AUDIO/USD") is False
    assert config.is_crypto("RIO/USD") is False
    assert config.is_crypto("EUR/USD") is False
    assert config.is_crypto("NAS100") is False

    # Thursday Nov 12 2026: NY RTH (09:30-16:00 EST) == 14:30-21:00 UTC
    assert config.is_market_open("NAS100", datetime(2026, 11, 12, 15, 0, tzinfo=timezone.utc)) is True
    assert config.is_market_open("NAS100", datetime(2026, 11, 12, 21, 5, tzinfo=timezone.utc)) is False
    assert config.is_market_open("QQQ", datetime(2026, 11, 13, 2, 0, tzinfo=timezone.utc)) is False


def test_decimal_formatting_non_power_of_10_and_bracket_clamping(isolated_executor):
    ex = isolated_executor
    assert ex._api_price("TICK5USDT", 0.1234) == "0.1235"
    assert ex._api_qty("TICK5USDT", 18.9) == "15"
    assert ex._api_price("MICROUSDT", 1.234e-05) == "0.00001234"
    assert "e" not in ex._api_price("MICROUSDT", 1.234e-05).lower()

    ex.get_account_balance = lambda: {"available_usdt": 100.0, "total_wallet_balance": 100.0, "simulated": False}
    ex.leverage_brackets["BTCUSDT"] = 12
    sizing = ex.calculate_sizing_and_leverage("BTCUSDT", entry=100.0, stop_loss=99.9, price_scale=1.0)
    assert sizing["valid"] is True
    assert sizing["leverage"] <= 12
    assert sizing["expected_loss_at_sl"] <= 5.0


def test_execute_signal_aborts_if_margin_or_leverage_fails(isolated_executor):
    ex = isolated_executor
    ex.symbol_filters["OPUSDT"] = ex.symbol_filters["BTCUSDT"]
    sig = {"symbol": "OP/USD", "direction": "LONG", "entry": 100.0, "stop_loss": 98.0, "tp1": 102.5, "tp2": 105.0, "is_limit": True}

    calls = []
    ex.get_account_balance = lambda: {"available_usdt": 100.0, "total_wallet_balance": 100.0, "simulated": False, "valid": True}
    ex.ensure_isolated_margin = lambda s: False
    ex._request = lambda *a, **kw: calls.append((a, kw)) or {}
    res = ex.execute_signal(sig)
    assert res["status"] == "ENTRY_FAILED"
    assert [c for c in calls if c[0][0] == "POST"] == []

    ex.ensure_isolated_margin = lambda s: True
    ex.set_leverage = lambda s, leverage: False
    res2 = ex.execute_signal(sig)
    assert res2["status"] == "ENTRY_FAILED"
    assert [c for c in calls if c[0][0] == "POST"] == []


def test_execute_signal_emergency_flattens_if_initial_sl_fails(isolated_executor):
    ex = isolated_executor
    ex.ensure_isolated_margin = lambda s: True
    ex.set_leverage = lambda s, leverage: True
    ex.get_futures_market_price = lambda s, side: 100.0
    ex.get_account_balance = lambda: {"available_usdt": 100.0, "total_wallet_balance": 100.0, "simulated": False}

    flattened = []
    ex._emergency_flatten = lambda *args: (flattened.append(args) or True)

    def fake_request(method, endpoint, params=None, signed=False, **kw):
        if method == "POST" and endpoint == "/fapi/v1/order":
            return {"orderId": 101, "avgPrice": "100.0", "executedQty": "2.0"}
        if method == "POST" and endpoint == "/fapi/v1/algoOrder":
            return {"error": "HTTP_400", "raw": {"code": -2021, "msg": "Order would immediately trigger."}}
        return {}

    ex._request = fake_request
    sig = {"symbol": "BTC/USD", "direction": "LONG", "entry": 100.0, "stop_loss": 98.0, "tp1": 102.5, "tp2": 106.0, "is_limit": False}
    res = ex.execute_signal(sig)
    assert res["status"] == "ENTRY_FAILED"
    assert len(flattened) == 1


def test_execute_signal_limit_skips_reduce_only_tp1_until_filled(isolated_executor):
    ex = isolated_executor
    ex.ensure_isolated_margin = lambda s: True
    ex.set_leverage = lambda s, leverage: True
    ex.get_account_balance = lambda: {"available_usdt": 100.0, "total_wallet_balance": 100.0, "simulated": False}

    orders_sent = []

    def fake_request(method, endpoint, params=None, signed=False, **kw):
        orders_sent.append((method, endpoint, params))
        if method == "POST" and endpoint == "/fapi/v1/order":
            return {"orderId": 202}
        if method == "POST" and endpoint == "/fapi/v1/algoOrder":
            return {"algoId": 909}
        return {}

    ex._request = fake_request
    sig = {"symbol": "BTC/USD", "direction": "LONG", "entry": 100.0, "stop_loss": 98.0, "tp1": 102.5, "tp2": 106.0, "is_limit": True}
    res = ex.execute_signal(sig)
    assert res["status"] == "LIVE_SUBMITTED"
    post_orders = [p for m, e, p in orders_sent if m == "POST" and e == "/fapi/v1/order"]
    assert len(post_orders) == 1
    assert post_orders[0]["type"] == "LIMIT"


def test_replace_sl_safe_restores_old_sl_when_new_fails(isolated_executor):
    ex = isolated_executor
    ex._get_mark_price = lambda s: 103.0
    ex._get_open_algo_orders = lambda s: [{"algoId": 555, "orderType": "STOP_MARKET", "triggerPrice": "98.0"}]

    # 1. Normal (-2021 vb.) rette eski SL hiç silinmemelidir (PLACE-BEFORE-CANCEL)
    cancel_calls = []
    sl_attempts = []
    ex.cancel_open_orders = lambda *a, **kw: cancel_calls.append((a, kw))
    ex._cancel_algo_order = lambda sym, aid: cancel_calls.append((sym, aid)) or True
    ex._place_stop_loss_algo = lambda sym, side, trigger: sl_attempts.append(trigger) or {"error": "HTTP_400", "raw": {"code": -2021}}

    ok_non4130 = ex._replace_stop_loss_safe("BTCUSDT", "SELL", 100.0, fallback_sl_price=98.0)
    assert ok_non4130 is False
    assert cancel_calls == []
    assert sl_attempts == [100.0]

    # 2. Yalnızca Binance -4130 çakışmasında eski SL silinir; yeni SL yine başarısız olursa eski SL (98.0) geri kurulur
    sl_attempts2 = []

    def fake_place_4130(sym, side, trigger):
        sl_attempts2.append(trigger)
        if trigger == 100.0:
            return {"error": "HTTP_400", "raw": {"code": -4130, "msg": "An existing open stop order with closePosition"}}
        return {"algoId": 777}

    ex._place_stop_loss_algo = fake_place_4130
    ok_4130 = ex._replace_stop_loss_safe("BTCUSDT", "SELL", 100.0, fallback_sl_price=98.0)
    assert ok_4130 is False
    assert len(cancel_calls) >= 1
    assert sl_attempts2[-1] == 98.0


def test_reconcile_partial_loss_preserves_original_sl_and_restores_missing_sl(isolated_tracker):
    tr = isolated_tracker
    ex = tr.binance_executor
    trade = {
        "id": "BTCUSD_1", "symbol": "BTC/USD", "strategy": "SFP_VOLUME_ANOMALY",
        "direction": "LONG", "entry": 100.0, "original_sl": 98.0, "current_sl": 98.0,
        "tp1": 102.0, "tp2": 104.0, "quantity": 2.0, "status": "OPEN",
        "binance_executed": True, "opened_at": "2026-11-12T10:00:00+00:00",
    }
    tr.active_trades = [trade]
    ex.get_all_positions_map = lambda: {"BTCUSDT": 1.0}
    ex.get_recent_exit_summary = lambda *a: {
        "tp1_order": None,
        "final_order": {"avgPrice": "99.0", "executedQty": "1.0", "updateTime": 1794500000000},
    }
    restored = []
    ex.has_active_stop_loss = lambda s: False
    ex.restore_stop_loss = lambda t: restored.append(t["id"]) or True

    events = tr.reconcile_with_binance()
    assert any(e["action"] == "MANUAL_PARTIAL_REDUCE" for e in events)
    assert tr.active_trades[0]["status"] == "OPEN"
    assert tr.active_trades[0]["current_sl"] == 98.0
    assert tr.active_trades[0]["quantity"] == 1.0
    assert restored == ["BTCUSD_1"]


def test_rejected_binance_trade_not_kept_as_paper_and_live_risk_scope(isolated_tracker):
    tr = isolated_tracker
    ex = tr.binance_executor
    ex.execute_signal = lambda *a, **kw: {"status": "REJECTED_SIZING", "reason": "Yetersiz Bakiye"}

    sig = {"symbol": "BTC/USD", "direction": "LONG", "strategy": "SFP_VOLUME_ANOMALY", "entry": 100.0, "stop_loss": 98.0, "tp1": 102.0, "tp2": 105.0, "is_limit": False}
    opened = tr.register_trade(sig, {"risk_multiplier": 0.5, "gate_bias": "NEUTRAL_RANGE"})
    assert opened is False
    assert tr.active_trades == []
    assert tr.closed_trades[-1]["close_reason"] == "BINANCE_REJECTED"

    eng = BegonyaEngine.__new__(BegonyaEngine)
    eng.outcome_tracker = tr
    eng.notifier = Mock()
    eng.chart_renderer = Mock()
    eng.data_provider = Mock()
    eng.macro_client = Mock()
    eng.macro_client.evaluate_gate.return_value = {"allowed": True, "risk_multiplier": 0.5, "gate_bias": "NEUTRAL_RANGE"}
    eng._is_on_cooldown = lambda *a, **kw: False
    eng._record_signal_in_history = Mock()
    eng._log_telemetry = Mock()
    eng._observe = Mock()
    eng._process_candidate(None, {**sig, "grade": "AAA", "risk_pips": 2.0})
    eng.notifier.send_notification.assert_not_called()

    # Paper NAS100 tracking gap must not block crypto trades (live or shadow), but blocks FX
    active = [{"symbol": "NAS100", "status": "OPEN", "tracking_gap_at": "2026-11-12T21:00:00Z", "risk_multiplier": 0.9}]
    assert risk_rejection([], active, "BTC/USD", 1.0, live_binance=True) is None
    assert risk_rejection([], active, "BTC/USD", 1.0, live_binance=False) is None
    assert risk_rejection([], active, "EUR/USD", 1.0, live_binance=False) == "UNRESOLVED_TRACKING_GAP"


def test_close_trade_deduplication_and_pending_limit_guard(isolated_tracker):
    tr = isolated_tracker
    t1 = {"id": "FETUSD_1", "symbol": "FET/USD", "direction": "LONG", "entry": 1.0, "original_sl": 0.9, "tp1": 1.1, "tp2": 1.3, "risk_multiplier": 1.0, "opened_at": "2026-11-12T10:00:00Z"}
    now = datetime(2026, 11, 12, 12, 0, tzinfo=timezone.utc)
    tr._close_trade(dict(t1), "TP2_HIT", 2.0, now)
    tr._close_trade(dict(t1), "TP2_HIT", 2.0, now)
    assert len(tr.closed_trades) == 1

    tr.active_trades = [{
        "id": "BTC_LIM", "symbol": "BTC/USD", "direction": "LONG",
        "entry": 100.0, "original_sl": 98.0, "current_sl": 98.0,
        "tp1": 102.0, "tp2": 105.0, "is_limit": True, "binance_executed": True,
        "status": "PENDING_LIMIT", "opened_at": "2026-11-12T10:00:00+00:00",
    }]
    tr.check_trade_progress("BTC/USD", {"datetime": "2026-11-12T10:01:00+00:00", "open": 101.0, "high": 101.5, "low": 99.5, "close": 100.8})
    assert tr.active_trades[0]["status"] == "PENDING_LIMIT"
