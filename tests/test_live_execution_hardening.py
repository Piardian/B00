import json
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest
import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sfp_orb_engine import binance_executor, outcome_tracker, execution_policy
from sfp_orb_engine.news_guard import NewsGuard
from sfp_orb_engine.macro_gate_client import MacroGateClient


@pytest.fixture
def isolated_env(tmp_path, monkeypatch):
    monkeypatch.setattr(binance_executor, "BINANCE_ORDERS_FILE", tmp_path / "binance_orders.json")
    monkeypatch.setattr(outcome_tracker, "ACTIVE_TRADES_FILE", tmp_path / "active_trades.json")
    monkeypatch.setattr(outcome_tracker, "CLOSED_LEDGER_FILE", tmp_path / "trade_ledger.json")
    monkeypatch.setattr(binance_executor.time, "sleep", lambda s: None)
    monkeypatch.setattr(binance_executor.BinanceExecutor, "_sync_server_time", lambda self: None)
    monkeypatch.setattr(binance_executor.BinanceExecutor, "_load_and_cache_exchange_info", lambda self: None)
    monkeypatch.setattr(binance_executor.BinanceExecutor, "_load_leverage_brackets", lambda self: None)

    ex = binance_executor.BinanceExecutor()
    ex.api_key = "test_api_key_long_enough"
    ex.api_secret = "test_api_secret_long_enough"
    ex.live_trading = True
    ex.symbol_filters = {
        "BTCUSDT": {
            "price_precision": 2,
            "qty_precision": 3,
            "tick_size": 0.01,
            "tick_size_str": "0.01",
            "step_size": 0.001,
            "step_size_str": "0.001",
            "min_qty": 0.001,
            "min_notional": 5.0,
        }
    }
    ex.leverage_brackets = {"BTCUSDT": 50}
    ex.notifier = None

    tr = outcome_tracker.OutcomeTracker(notifier=Mock(), enable_binance_executor=False)
    tr.binance_executor = ex
    return ex, tr, tmp_path


def _sig(is_limit=True):
    return {
        "id": "SIG_TEST_1",
        "symbol": "BTC/USD",
        "strategy": "SFP_VOLUME_ANOMALY",
        "direction": "LONG",
        "entry": 100.0,
        "stop_loss": 98.0,
        "tp1": 102.0,
        "tp2": 104.0,
        "is_limit": is_limit,
    }


def test_balance_fails_closed_when_api_unavailable(isolated_env):
    ex, _, _ = isolated_env
    ex._request = lambda *a, **kw: {"error": "API_TIMEOUT"}
    bal = ex.get_account_balance(require_fresh=True)
    assert bal["valid"] is False
    assert bal["available_usdt"] == 0.0

    sizing = ex.calculate_sizing_and_leverage("BTCUSDT", entry=100.0, stop_loss=98.0)
    assert sizing["valid"] is False


def test_order_post_timeout_queries_before_retry_no_duplicate(isolated_env):
    ex, _, _ = isolated_env
    post_count = 0
    get_count = 0

    class TimeoutSession:
        def post(self, *a, **kw):
            nonlocal post_count
            post_count += 1
            raise requests.exceptions.ReadTimeout("timeout")

        def get(self, url, *a, **kw):
            nonlocal get_count
            get_count += 1
            resp = Mock()
            resp.status_code = 200
            if "fapi/v1/order" in url:
                resp.json.return_value = {"orderId": 888, "clientOrderId": "CID_1", "status": "FILLED"}
            else:
                resp.json.return_value = {}
            return resp

    ex.session = TimeoutSession()
    resp = ex._request("POST", "/fapi/v1/order", params={"symbol": "BTCUSDT", "newClientOrderId": "CID_1"}, signed=True)
    assert resp["orderId"] == 888
    assert post_count == 1
    assert get_count >= 1

    # When lookup also cannot verify, never blind-retry POST
    class TotalFailSession:
        def __init__(self):
            self.posts = 0

        def post(self, *a, **kw):
            self.posts += 1
            raise requests.exceptions.ReadTimeout("timeout")

        def get(self, *a, **kw):
            raise requests.exceptions.ConnectionError("down")

    fail_sess = TotalFailSession()
    ex.session = fail_sess
    amb = ex._request("POST", "/fapi/v1/order", params={"symbol": "BTCUSDT", "newClientOrderId": "CID_2"}, signed=True)
    assert amb["error"] == "AMBIGUOUS_ORDER_STATUS"
    assert amb["uncertain"] is True
    assert fail_sess.posts == 1


def test_emergency_flatten_and_close_preserve_sl_when_position_read_fails(isolated_env):
    ex, tr, _ = isolated_env
    calls = []

    def fake_request(method, endpoint, params=None, signed=False, **kw):
        calls.append((method, endpoint))
        if endpoint in ("/fapi/v2/positionRisk", "/fapi/v2/account"):
            return {"error": "API_DOWN"}
        return {}

    ex._request = fake_request
    assert ex._emergency_flatten("BTCUSDT", "SELL", "TEST", "read fail") is False
    assert ex.sync_outcome_event("EVENT_CLOSED", {"symbol": "BTC/USD", "direction": "LONG"}) is False
    assert [c for c in calls if c[0] == "DELETE"] == []

    trade = {
        "id": "T_CLOSE_PEND",
        "symbol": "BTC/USD",
        "direction": "LONG",
        "entry": 100.0,
        "original_sl": 98.0,
        "current_sl": 98.0,
        "tp1": 102.0,
        "tp2": 104.0,
        "quantity": 1.0,
        "status": "OPEN",
        "binance_executed": True,
        "opened_at": "2026-11-12T10:00:00+00:00",
    }
    tr.active_trades = [trade]
    from datetime import datetime, timezone
    closed_ok = tr._close_trade(trade, "STOP_LOSS", -1.0, datetime.now(timezone.utc))
    assert closed_ok is False
    assert trade["status"] == "CLOSE_PENDING"
    assert len(tr.closed_trades) == 0


def test_limit_sl_rejection_checks_fill_and_marks_unprotected(isolated_env):
    ex, tr, _ = isolated_env
    ex.ensure_isolated_margin = lambda s: True
    ex.set_leverage = lambda s, leverage=10: True
    ex.is_hedge_mode = lambda: False
    ex.get_account_balance = lambda require_fresh=True: {"available_usdt": 100.0, "total_wallet_balance": 100.0, "valid": True}

    def fake_request(method, endpoint, params=None, signed=False, **kw):
        if method == "POST" and endpoint == "/fapi/v1/order":
            return {"orderId": 500, "executedQty": "0.0"}
        if method == "POST" and endpoint == "/fapi/v1/algoOrder":
            return {"error": "HTTP_400", "raw": {"code": -2021}}
        if method == "GET" and endpoint == "/fapi/v1/order":
            return {"orderId": 500, "executedQty": "1.0"}
        if method == "GET" and endpoint == "/fapi/v2/positionRisk":
            return [{"symbol": "BTCUSDT", "positionAmt": "1.0"}]
        return {}

    ex._request = fake_request
    ex._emergency_flatten = lambda *a, **kw: False
    res = ex.execute_signal(_sig(is_limit=True))
    assert res["status"] == "UNPROTECTED_OPEN"

    # Registering UNPROTECTED_OPEN stays in active_trades with sl_repair_pending=True and locks new trades
    ex.execute_signal = lambda *a, **kw: res
    tr.register_trade(_sig(is_limit=True))
    assert len(tr.active_trades) == 1
    assert tr.active_trades[0]["sl_repair_pending"] is True
    assert execution_policy.risk_rejection(tr.closed_trades, tr.active_trades, "ETH/USD", 1.0, live_binance=True) == "LIVE_POSITION_SAFETY_LOCK"


def test_tp1_rejection_marks_tp1_update_pending_and_reconcile_retries(isolated_env):
    ex, tr, _ = isolated_env
    ex.ensure_isolated_margin = lambda s: True
    ex.set_leverage = lambda s, leverage=10: True
    ex.is_hedge_mode = lambda: False
    ex.get_futures_market_price = lambda s, side: 100.0
    ex.get_account_balance = lambda require_fresh=True: {"available_usdt": 100.0, "total_wallet_balance": 100.0, "valid": True}

    tp1_attempts = 0

    def fake_request(method, endpoint, params=None, signed=False, **kw):
        nonlocal tp1_attempts
        if method == "POST" and endpoint == "/fapi/v1/order":
            if (params or {}).get("type") == "MARKET":
                return {"orderId": 701, "avgPrice": "100.0", "executedQty": "2.0"}
            tp1_attempts += 1
            if tp1_attempts <= 2:
                return {"error": "HTTP_400"}
            return {"orderId": 702}
        if method == "POST" and endpoint == "/fapi/v1/algoOrder":
            return {"algoId": 801}
        if method == "GET" and endpoint == "/fapi/v2/positionRisk":
            return [{"symbol": "BTCUSDT", "positionAmt": "2.0"}]
        if method == "GET" and endpoint == "/fapi/v1/openOrders":
            return []
        if method == "GET" and endpoint == "/fapi/v1/openAlgoOrders":
            return [{"algoId": 801, "orderType": "STOP_MARKET", "triggerPrice": "98.0"}]
        return {}

    ex._request = fake_request
    tr.register_trade(_sig(is_limit=False))
    assert len(tr.active_trades) == 1
    assert tr.active_trades[0].get("tp1_update_pending") is True

    # Next reconcile retries placing TP1 and clears pending flag
    tr.reconcile_with_binance()
    assert tp1_attempts == 3
    assert tr.active_trades[0].get("tp1_update_pending") is False


def test_reconcile_be_retry_persists_across_reduced_quantity(isolated_env):
    ex, tr, _ = isolated_env
    tr.active_trades = [{
        "id": "BE_RETRY_1",
        "symbol": "BTC/USD",
        "direction": "LONG",
        "entry": 100.0,
        "original_sl": 98.0,
        "current_sl": 98.0,
        "tp1": 102.0,
        "tp2": 104.0,
        "quantity": 2.0,
        "status": "OPEN",
        "binance_executed": True,
        "opened_at": "2026-11-12T10:00:00+00:00",
    }]
    ex.get_all_positions_map = lambda: {"BTCUSDT": 1.0}
    ex.get_recent_exit_summary = lambda *a: {"tp1_order": {"avgPrice": "102.0", "updateTime": 1762945200000}, "final_order": None}
    ex.has_active_stop_loss = lambda s: True

    sync_calls = []
    def fake_sync(ev, t):
        sync_calls.append(ev)
        return len(sync_calls) >= 2

    ex.sync_outcome_event = fake_sync
    tr.reconcile_with_binance()
    assert tr.active_trades[0]["status"] == "OPEN"
    assert tr.active_trades[0]["be_update_pending"] is True

    # Poll 2: quantity is already 1.0 (equal to pos_amt 1.0), yet BE MUST STILL BE RETRIED!
    tr.reconcile_with_binance()
    assert sync_calls == ["EVENT_TP1_HIT", "EVENT_TP1_HIT"]
    assert tr.active_trades[0]["status"] == "TP1_HIT"
    assert "be_update_pending" not in tr.active_trades[0]


def test_reconcile_partial_limit_fill_preserves_planned_quantity(isolated_env):
    ex, tr, _ = isolated_env
    tr.active_trades = [{
        "id": "PARTIAL_LIM_1",
        "symbol": "BTC/USD",
        "direction": "LONG",
        "entry": 100.0,
        "original_sl": 98.0,
        "current_sl": 98.0,
        "tp1": 102.0,
        "tp2": 104.0,
        "quantity": 1.0,
        "status": "PENDING_LIMIT",
        "binance_executed": True,
        "opened_at": "2026-11-12T10:00:00+00:00",
    }]
    ex.get_all_positions_map = lambda: {"BTCUSDT": 0.2}
    ex.ensure_limit_fill_protection = lambda t, amt: True
    ex.has_active_stop_loss = lambda s: True

    tr.reconcile_with_binance()
    t = tr.active_trades[0]
    assert t["status"] == "OPEN"
    assert t["fill_model"] == "LIMIT_PARTIAL_FILL"
    assert t["planned_quantity"] == 1.0
    assert t["quantity"] == 1.0
    assert t["filled_quantity"] == 0.2


def test_hedge_mode_rejected_and_positions_sum_across_sides(isolated_env):
    ex, _, _ = isolated_env

    def fake_req(method, endpoint, params=None, signed=False, **kw):
        if endpoint == "/fapi/v1/positionSide/dual":
            return {"dualSidePosition": True}
        if endpoint == "/fapi/v2/balance":
            return [{"asset": "USDT", "availableBalance": "100.0", "balance": "100.0"}]
        if endpoint == "/fapi/v2/positionRisk":
            return [
                {"symbol": "BTCUSDT", "positionSide": "LONG", "positionAmt": "0.5", "entryPrice": "100.0"},
                {"symbol": "BTCUSDT", "positionSide": "SHORT", "positionAmt": "0.0", "entryPrice": "0.0"},
            ]
        return {}

    ex._request = fake_req
    assert ex.is_hedge_mode() is True
    pos_map = ex.get_all_positions_map()
    assert pos_map["BTCUSDT"] == pytest.approx(0.5)

    res = ex.execute_signal(_sig(is_limit=True))
    assert res["status"] == "ENTRY_FAILED"
    assert "hedge" in res.get("error", "").lower()


def test_reconcile_unknown_zero_exit_holds_until_verified_then_unknown_reason(isolated_env):
    ex, tr, _ = isolated_env
    tr.active_trades = [{
        "id": "UNK_1",
        "symbol": "BTC/USD",
        "direction": "LONG",
        "entry": 100.0,
        "original_sl": 98.0,
        "current_sl": 98.0,
        "tp1": 102.0,
        "tp2": 104.0,
        "quantity": 1.0,
        "status": "OPEN",
        "binance_executed": True,
        "opened_at": "2026-11-12T10:00:00+00:00",
    }]
    ex.get_all_positions_map = lambda: {}
    ex.get_open_position_amt = lambda s: 0.0
    ex.get_recent_exit_summary = lambda *a: {"final_order": None}

    for i in range(4):
        tr.reconcile_with_binance()
        assert len(tr.active_trades) == 1
        assert tr.active_trades[0]["status"] == "EXIT_UNCONFIRMED"
        assert tr.closed_trades == []

    # 5th poll closes cleanly as EXIT_UNKNOWN_UNVERIFIED with 0.0R (not fake -1.0R STOP_LOSS)
    tr.reconcile_with_binance()
    assert tr.active_trades == []
    assert len(tr.closed_trades) == 1
    assert tr.closed_trades[0]["close_reason"] == "EXIT_UNKNOWN_UNVERIFIED"
    assert tr.closed_trades[0]["net_r"] == 0.0


def test_reconcile_discovers_orphan_position_and_locks_new_entries(isolated_env):
    ex, tr, _ = isolated_env
    ex.orders = [{
        "id": "ORD_ORPHAN_1",
        "binance_symbol": "BTCUSDT",
        "direction": "LONG",
        "entry": 100.0,
        "sl": 98.0,
        "tp1": 102.0,
        "tp2": 104.0,
    }]
    ex.get_all_positions_map = lambda: {"BTCUSDT": 0.4}
    ex.get_open_position_amt = lambda s: 0.4
    ex.get_positions_detailed = lambda: {"BTCUSDT": {"direction": "LONG", "entryPrice": 100.0, "amt": 0.4}}
    ex.has_active_stop_loss = lambda s: False
    restored = []
    ex.restore_stop_loss = lambda t: restored.append(t["binance_symbol"]) or True

    events = tr.reconcile_with_binance()
    assert any(ev["action"] == "ORPHAN_POSITION_DETECTED" for ev in events)
    assert restored == ["BTCUSDT"]
    assert tr.active_trades[0]["status"] == "ORPHAN_MANAGED"
    assert execution_policy.risk_rejection([], tr.active_trades, "ETH/USD", 1.0, live_binance=True) == "LIVE_POSITION_SAFETY_LOCK"


def test_usertrades_fallback_when_allorders_has_no_exit(isolated_env):
    ex, _, _ = isolated_env

    def fake_req(method, endpoint, params=None, signed=False, **kw):
        if endpoint == "/fapi/v1/allOrders":
            return []
        if endpoint == "/fapi/v1/userTrades":
            return [{"side": "SELL", "price": "104.0", "qty": "1.0", "realizedPnl": "4.0", "commission": "0.1", "commissionAsset": "USDT", "time": 1762946000000, "orderId": 999}]
        return {}

    ex._request = fake_req
    summary = ex.get_recent_exit_summary("BTCUSDT", "SELL", 1762945000000)
    assert summary is not None
    assert summary["final_order"] is not None
    assert float(summary["latest_avg_price"]) == pytest.approx(104.0)
    assert summary["realized_net_usd"] == pytest.approx(3.9)


def test_news_guard_reloads_and_fails_closed_on_corrupt_json_and_macro_decoupling(tmp_path):
    nf = tmp_path / "news.json"
    nf.write_text(json.dumps({"scheduled_events": []}), encoding="utf-8")
    ng = NewsGuard(news_file=nf)
    assert ng.check_freeze("BTC/USD")["is_frozen"] is False

    nf.write_text("{corrupt json", encoding="utf-8")
    ng._loaded_mtime = -1.0  # force reload detection regardless of FS timestamp granularity
    res = ng.check_freeze("BTC/USD")
    assert res["is_frozen"] is True
    assert res["event_id"] == "NEWS_CONFIG_CORRUPT"

    macro_file = tmp_path / "macro.json"
    from datetime import datetime, timezone
    macro_file.write_text(
        json.dumps({"timestamp": datetime.now(timezone.utc).isoformat(), "btc_decoupling_active": True}),
        encoding="utf-8",
    )
    mc = MacroGateClient(gate_path=macro_file)
    state = mc.get_macro_state()
    assert state["btc_decoupling_active"] is True


def test_production_news_events_covers_nov_2026_to_jan_2027_and_currency_scopes():
    from datetime import datetime, timezone

    ng = NewsGuard(calendar_file=Path("nonexistent_calendar_file_for_static_test.json"))
    assert ng.config_corrupt is False

    # 2026-11-13 13:30Z US PPI freeze affects USD/crypto
    res_ppi = ng.check_freeze("SOL/USD", now_utc=datetime(2026, 11, 13, 13, 25, tzinfo=timezone.utc))
    assert res_ppi["is_frozen"] is True
    assert res_ppi["event_id"] == "US_PPI_2026_11_13"

    # 2026-12-09 FOMC decision + press conference window (after=50m)
    res_fomc = ng.check_freeze("BTC/USD", now_utc=datetime(2026, 12, 9, 19, 35, tzinfo=timezone.utc))
    assert res_fomc["is_frozen"] is True
    assert res_fomc["event_id"] == "FOMC_2026_12_09"

    # 2026-12-17 ECB only freezes EUR pairs, not BTC/USD
    res_ecb_eur = ng.check_freeze("EURUSD", now_utc=datetime(2026, 12, 17, 13, 45, tzinfo=timezone.utc))
    res_ecb_btc = ng.check_freeze("BTC/USD", now_utc=datetime(2026, 12, 17, 13, 45, tzinfo=timezone.utc))
    assert res_ecb_eur["is_frozen"] is True
    assert res_ecb_eur["event_id"] == "ECB_2026_12_17"
    assert res_ecb_btc["is_frozen"] is False

    # 2027-01-08 US NFP covered
    res_nfp = ng.check_freeze("ETH/USD", now_utc=datetime(2027, 1, 8, 13, 35, tzinfo=timezone.utc))
    assert res_nfp["is_frozen"] is True
    assert res_nfp["event_id"] == "US_NFP_2027_01_08"


def test_news_guard_merges_calendar_cache_and_stays_resilient(tmp_path):
    from datetime import datetime, timezone

    nf = tmp_path / "news.json"
    cal = tmp_path / "calendar_cache.json"
    nf.write_text(json.dumps({"scheduled_events": []}), encoding="utf-8")
    cal.write_text(
        json.dumps({
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "events": [
                {
                    "title": "Retail Sales m/m",
                    "country": "USD",
                    "date": "2026-11-17T08:30:00-05:00",
                    "impact": "High",
                },
                {
                    "title": "Minor Speech",
                    "country": "USD",
                    "date": "2026-11-18T10:00:00-05:00",
                    "impact": "Low",
                },
            ],
        }),
        encoding="utf-8",
    )

    ng = NewsGuard(news_file=nf, calendar_file=cal)
    assert ng.check_freeze("BTC/USD", now_utc=datetime(2026, 11, 17, 13, 25, tzinfo=timezone.utc))["is_frozen"] is True
    assert ng.check_freeze("BTC/USD", now_utc=datetime(2026, 11, 18, 15, 0, tzinfo=timezone.utc))["is_frozen"] is False

    # Corrupt calendar cache must not trigger NEWS_CONFIG_CORRUPT fail-closed lock
    cal.write_text("{broken json", encoding="utf-8")
    ng._calendar_mtime = -1.0
    res_corrupt_cal = ng.check_freeze("BTC/USD", now_utc=datetime(2026, 11, 17, 13, 25, tzinfo=timezone.utc))
    assert ng.config_corrupt is False
    assert res_corrupt_cal["is_frozen"] is False


def test_sfp_detector_keeps_tp1_at_1r_when_opposing_pool_beyond_1r():
    from sfp_orb_engine.sfp_detector import SFPDetector

    det = SFPDetector()
    # SHORT setup: entry=100.0, risk=2.0 -> 1.0R=98.0, 2.0R=96.0
    # Opposing pools at 97.1 (~1.42R) and 96.5 (~1.71R) must NOT push TP1 past 1.0R;
    # Pool at 95.0 (~2.45R) >= 2.0R can snap TP2.
    pools = {
        "pdl": {"price": 97.1, "pool_label": "PDL"},
        "asian_low": {"price": 96.5, "pool_label": "ASIAN_LOW"},
        "swing_lows": [{"price": 95.0, "pool_label": "SWING_LOW"}],
    }
    res = det._find_magnetic_targets("SHORT", entry=100.0, risk=2.0, atr=1.0, pools_data=pools, curr_close=100.0)
    assert res["tp1"] == pytest.approx(98.0)
    assert res["tp1_r"] == pytest.approx(1.0)
    assert res["tp1_note"] == "Standart 1.0R"
    assert res["tp2"] == pytest.approx(95.0 + 1.0 * 0.05)
    assert res["rr_ratio"] >= 2.0


def test_execute_signal_reanchors_tp1_tp2_to_live_fill_entry_and_odd_lot_reconcile(isolated_env):
    ex, tr, _ = isolated_env
    ex.symbol_filters["SUIUSDT"] = {
        "price_precision": 4,
        "qty_precision": 1,
        "tick_size": 0.0001,
        "tick_size_str": "0.0001",
        "step_size": 0.1,
        "step_size_str": "0.1",
        "min_qty": 0.1,
        "min_notional": 5.0,
    }
    ex.leverage_brackets["SUIUSDT"] = 50
    ex.ensure_isolated_margin = lambda s: True
    ex.set_leverage = lambda s, leverage=10: True
    ex.is_hedge_mode = lambda: False
    ex.get_account_balance = lambda require_fresh=True: {"available_usdt": 500.0, "total_wallet_balance": 500.0, "valid": True}
    ex.get_futures_market_price = lambda s, side="": 0.8091

    posted_limit_tps = []

    def fake_request(method, endpoint, params=None, signed=False, **kw):
        params = params or {}
        if method == "POST" and endpoint == "/fapi/v1/order":
            if params.get("type") == "MARKET":
                return {"orderId": 1001, "status": "FILLED", "executedQty": "503.9", "avgPrice": "0.8091"}
            if params.get("type") == "LIMIT":
                posted_limit_tps.append(dict(params))
                return {"orderId": 1001 + len(posted_limit_tps), "status": "NEW"}
        if method == "POST" and endpoint == "/fapi/v1/algoOrder":
            return {"algoId": 2001, "algoStatus": "NEW"}
        if method == "GET" and endpoint == "/fapi/v2/positionRisk":
            return [{"symbol": "SUIUSDT", "positionAmt": "-503.9", "entryPrice": "0.8091"}]
        if method == "GET" and endpoint in ("/fapi/v1/openAlgoOrders", "/fapi/v1/algoOrder"):
            return [{"algoId": 2001, "symbol": "SUIUSDT", "orderType": "STOP_MARKET", "algoStatus": "NEW", "triggerPrice": "0.8178"}]
        return {}

    ex._request = fake_request
    sig = {
        "id": "SUIUSD_TEST_REANCHOR",
        "symbol": "SUI/USD",
        "strategy": "SFP_VOLUME_ANOMALY",
        "direction": "SHORT",
        "entry": 0.8014,
        "stop_loss": 0.81781,
        "tp1": 0.78499,
        "tp2": 0.75217,
        "tp1_r": 1.0,
        "rr_ratio": 3.0,
        "is_limit": False,
    }
    res = ex.execute_signal(sig)
    assert res["status"] == "LIVE_SUBMITTED"
    # Live fill entry=0.8091, SL=0.8178 -> actual_risk=0.0087 -> 1R TP1=0.8004, 3R TP2=0.7830
    assert res["order"]["entry_price"] == pytest.approx(0.8091, abs=1e-4)
    assert res["order"]["tp1_price"] == pytest.approx(0.8004, abs=1e-4)
    assert res["order"]["tp2_price"] == pytest.approx(0.7830, abs=1e-4)

    tp_prices = [float(p["price"]) for p in posted_limit_tps]
    assert len(tp_prices) == 1
    assert tp_prices[0] == pytest.approx(0.8004, abs=1e-4)

    # Mock register_trade's execute_signal dependency with res and check stored trade metadata
    ex.execute_signal = lambda *a, **kw: res
    tr.enable_binance_executor = True
    reg = tr.register_trade(sig)
    assert reg
    assert len(tr.active_trades) == 1
    stored = tr.active_trades[-1]
    assert stored["tp1"] == pytest.approx(0.8004, abs=1e-4)
    assert stored["tp1_r"] == pytest.approx(1.0, abs=0.05)

    # Also verify odd step-size partial TP reduction: qty=3 -> rem=2 (2/3 = 0.6667 <= 0.70) moves SL to BE
    tr.active_trades = [{
        "id": "ODD_LOT_1",
        "symbol": "BTC/USD",
        "direction": "LONG",
        "entry": 100.0,
        "original_sl": 98.0,
        "current_sl": 98.0,
        "tp1": 102.0,
        "tp2": 104.0,
        "quantity": 3.0,
        "status": "OPEN",
        "binance_executed": True,
        "opened_at": "2026-11-12T10:00:00+00:00",
    }]
    ex.get_all_positions_map = lambda: {"BTCUSDT": 2.0}
    ex.get_recent_exit_summary = lambda *a: {"tp1_order": {"avgPrice": "102.0", "updateTime": 1762945200000}, "final_order": None}
    ex.has_active_stop_loss = lambda s: True
    sync_calls = []
    ex.sync_outcome_event = lambda ev, t: sync_calls.append(ev) or True
    tr.reconcile_with_binance()
    assert sync_calls == ["EVENT_TP1_HIT"]
    assert tr.active_trades[0]["status"] == "TP1_HIT"


