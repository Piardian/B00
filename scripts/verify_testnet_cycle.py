"""
Begonya 00 - Binance Futures Testnet Guvenli Dogrulama Betigi

Canli mainnet anahtarlarina ve calisan botun `data/` dosyalarina DOKUNMADAN
yalnizca `https://testnet.binancefuture.com` uzerinde baglanti, borsa filtresi,
emir yerlestirme, SL/TP dogrulama, BE stop tasima ve temiz kapatma adimlarini
izole gecici dosyalarda test eder.
"""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Dict

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from sfp_orb_engine import binance_executor, outcome_tracker


def _init_isolated_testnet_executor(
    tmp_dir: Path,
    api_key: str,
    api_secret: str,
    live_trading: bool,
) -> binance_executor.BinanceExecutor:
    binance_executor.BINANCE_ORDERS_FILE = tmp_dir / "binance_orders.json"
    binance_executor.BINANCE_CACHE_FILE = tmp_dir / "binance_exchange_info_cache.json"
    outcome_tracker.ACTIVE_TRADES_FILE = tmp_dir / "active_trades.json"
    outcome_tracker.CLOSED_LEDGER_FILE = tmp_dir / "trade_ledger.json"

    ex = binance_executor.BinanceExecutor(
        api_key=api_key,
        api_secret=api_secret,
        testnet=True,
        live_trading=live_trading,
    )
    ex.notifier = None
    if not ex.testnet or "testnet.binancefuture.com" not in ex.base_url:
        raise RuntimeError(f"Guvenlik ihlali: Testnet URL dogrulanamadi ({ex.base_url})")
    return ex


def run_public_check(symbol: str) -> int:
    with tempfile.TemporaryDirectory(prefix="begonya_testnet_") as td:
        ex = _init_isolated_testnet_executor(Path(td), api_key="", api_secret="", live_trading=False)
        mapping = ex.map_symbol(symbol)
        if not mapping:
            raise RuntimeError(f"Sembol desteklenmiyor: {symbol}")
        binance_symbol, price_scale = mapping

        time_resp = ex._request("GET", "/fapi/v1/time")
        if not isinstance(time_resp, dict) or "serverTime" not in time_resp:
            raise RuntimeError(f"Testnet /fapi/v1/time yaniti gecersiz: {time_resp}")

        if binance_symbol not in ex.symbol_filters:
            raise RuntimeError(f"Testnet exchangeInfo icinde {binance_symbol} bulunamadi.")

        flt = ex.symbol_filters[binance_symbol]
        live_px = ex.get_futures_market_price(binance_symbol, "BUY")
        if live_px is None or live_px <= 0:
            raise RuntimeError(f"Testnet bookTicker/fiyat okunamadi: {binance_symbol}")

        formatted_px = ex.format_price(binance_symbol, live_px)
        bal_sim = ex.get_account_balance(require_fresh=True)
        if bal_sim.get("simulated") is not True or bal_sim.get("valid") is not True:
            raise RuntimeError(f"Anahtarsiz simulasyon bakiye yaniti beklenen degil: {bal_sim}")

        ex_fail = _init_isolated_testnet_executor(
            Path(td),
            api_key="dummy_invalid_testnet_key_123456",
            api_secret="dummy_invalid_testnet_secret_123456",
            live_trading=True,
        )
        bal_fail = ex_fail.get_account_balance(require_fresh=True)
        if bal_fail.get("valid") is not False or bal_fail.get("available_usdt") != 0.0:
            raise RuntimeError(f"Yetkisiz Testnet bakiye cagrisi fail-closed calismadi: {bal_fail}")

        print("[PASS] Testnet public dogrulamasi basarili:")
        print(f"  - Base URL      : {ex.base_url}")
        print(f"  - Server Time   : {time_resp['serverTime']} (offset={ex.time_offset}ms)")
        print(f"  - Symbol Filters: {len(ex.symbol_filters)} sembol yuklendi")
        print(f"  - {binance_symbol}      : live_px={live_px}, tick={flt.get('tick_size_str')}, step={flt.get('step_size_str')}, formatted={formatted_px}, scale={price_scale}")
        print("  - Fail-Closed   : Gecersiz Testnet anahtarinda valid=False, available_usdt=0.0 dondu")
        return 0


def _assert_clean_symbol(ex: binance_executor.BinanceExecutor, binance_symbol: str) -> None:
    pos_amt = ex.get_open_position_amt(binance_symbol)
    if pos_amt is None or pos_amt > 1e-8:
        raise RuntimeError(f"Temizlik sonrasi hala acik pozisyon var: {binance_symbol} amt={pos_amt}")

    open_orders = ex._request("GET", "/fapi/v1/openOrders", params={"symbol": binance_symbol}, signed=True)
    if isinstance(open_orders, list) and open_orders:
        raise RuntimeError(f"Temizlik sonrasi hala acik normal emir var: {open_orders}")

    algo_orders = ex._get_open_algo_orders(binance_symbol)
    if algo_orders:
        raise RuntimeError(f"Temizlik sonrasi hala acik algo emir var: {algo_orders}")


def run_full_testnet_cycle(
    symbol: str,
    api_key: str,
    api_secret: str,
    include_limit_test: bool = False,
) -> int:
    with tempfile.TemporaryDirectory(prefix="begonya_testnet_live_") as td:
        ex = _init_isolated_testnet_executor(Path(td), api_key=api_key, api_secret=api_secret, live_trading=True)
        if not ex.is_configured():
            raise RuntimeError("Testnet API anahtari format olarak eksik veya cok kisa.")

        mapping = ex.map_symbol(symbol)
        if not mapping:
            raise RuntimeError(f"Sembol desteklenmiyor: {symbol}")
        binance_symbol, price_scale = mapping

        bal = ex.get_account_balance(require_fresh=True)
        if not bal.get("valid"):
            raise RuntimeError(f"Testnet kimlik dogrulamasi basarisiz: {bal}")
        if ex.is_hedge_mode():
            raise RuntimeError("Testnet hesabi Hedge Modu'nda; Begonya00 One-Way mod bekler.")

        _assert_clean_symbol(ex, binance_symbol)

        live_fut_px = ex.get_futures_market_price(binance_symbol, "BUY")
        if live_fut_px is None or live_fut_px <= 0:
            raise RuntimeError(f"Testnet piyasa fiyati okunamadi: {binance_symbol}")

        entry_sig = live_fut_px / price_scale
        sl_sig = entry_sig * 0.98
        tp1_sig = entry_sig * 1.02
        tp2_sig = entry_sig * 1.04

        if include_limit_test:
            lim_entry = entry_sig * 0.85
            lim_sl = lim_entry * 0.98
            lim_tp1 = lim_entry * 1.02
            lim_tp2 = lim_entry * 1.04
            lim_res = ex.execute_signal({
                "id": f"TESTNET_LIM_{int(time.time())}",
                "symbol": symbol,
                "strategy": "TESTNET_VERIFY",
                "direction": "LONG",
                "entry": lim_entry,
                "stop_loss": lim_sl,
                "tp1": lim_tp1,
                "tp2": lim_tp2,
                "is_limit": True,
            })
            if lim_res.get("status") not in ("EXECUTED_LIVE", "FILLED", "NEW"):
                raise RuntimeError(f"Testnet LIMIT giris basarisiz: {lim_res}")
            ex.cancel_open_orders(binance_symbol)
            _assert_clean_symbol(ex, binance_symbol)
            print(f"[PASS] Testnet LIMIT emir + temiz iptal basarili ({binance_symbol})")

        mkt_res: Dict[str, Any] = ex.execute_signal({
            "id": f"TESTNET_MKT_{int(time.time())}",
            "symbol": symbol,
            "strategy": "TESTNET_VERIFY",
            "direction": "LONG",
            "entry": entry_sig,
            "stop_loss": sl_sig,
            "tp1": tp1_sig,
            "tp2": tp2_sig,
            "is_limit": False,
        })
        if mkt_res.get("status") not in ("EXECUTED_LIVE", "FILLED"):
            raise RuntimeError(f"Testnet MARKET giris basarisiz: {mkt_res}")

        try:
            pos_amt = ex.get_open_position_amt(binance_symbol)
            if pos_amt is None or pos_amt <= 0:
                raise RuntimeError(f"MARKET giris sonrasi Testnet pozisyonu gorunmuyor: amt={pos_amt}")

            if ex.has_active_stop_loss(binance_symbol) is not True:
                raise RuntimeError(f"MARKET giris sonrasi SL algo emri dogrulanamadi: {binance_symbol}")

            fill_entry = float(mkt_res.get("scaled_entry") or live_fut_px)
            tightened_sl = ex.format_price(binance_symbol, min(fill_entry, live_fut_px) * 0.992)
            be_ok = ex._replace_stop_loss_safe(
                binance_symbol,
                "SELL",
                tightened_sl,
                fallback_sl_price=ex.format_price(binance_symbol, sl_sig * price_scale),
            )
            if not be_ok:
                raise RuntimeError(f"SL guncelleme (_replace_stop_loss_safe -> {tightened_sl}) basarisiz oldu.")
            if ex.has_active_stop_loss(binance_symbol) is not True:
                raise RuntimeError(f"SL guncelleme sonrasi korumasiz pozisyon kaldi!")

            print("[PASS] Testnet MARKET + SL + TP1 + SL koruma kontrolu basarili:")
            print(f"  - Bakiye        : {bal.get('available_usdt'):.2f} USDT")
            print(f"  - Sembol / Qty  : {binance_symbol} amt={pos_amt}")
            print(f"  - Entry / BE    : {fill_entry} (be_move_ok={be_ok})")
            print(f"  - SL / TP1 Id   : sl={mkt_res.get('sl_algo_id')} tp1={mkt_res.get('tp1_order_id')}")
        finally:
            closed = ex._emergency_flatten(
                binance_symbol,
                "SELL",
                "TESTNET_VERIFY_CLEANUP",
                "Testnet dogrulama scripti otomatik temizligi",
            )
            if not closed:
                raise RuntimeError(f"Testnet temizlik kapatmasi basarisiz oldu: {binance_symbol}")
            _assert_clean_symbol(ex, binance_symbol)
            print(f"[PASS] Testnet temizlik tamamlandi: {binance_symbol} pozisyon=0, acik emir=0")

    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Begonya00 Binance Futures Testnet dogrulama araci")
    parser.add_argument("--public-check", action="store_true", help="API anahtari gerektirmeden Testnet baglanti ve filtre testi")
    parser.add_argument("--symbol", default="SOL/USD", help="Test edilecek ic sembol (varsayilan: SOL/USD)")
    parser.add_argument("--api-key", default=os.getenv("BINANCE_TESTNET_API_KEY", ""), help="Binance Futures Testnet API Key")
    parser.add_argument("--api-secret", default=os.getenv("BINANCE_TESTNET_API_SECRET", ""), help="Binance Futures Testnet API Secret")
    parser.add_argument("--include-limit-test", action="store_true", help="Uzak fiyatli LIMIT emir ac/iptal testini de calistir")
    args = parser.parse_args()

    if args.public_check:
        return run_public_check(args.symbol)

    if not args.api_key or not args.api_secret:
        print(
            "HATA: Tam Testnet emir testi icin BINANCE_TESTNET_API_KEY ve BINANCE_TESTNET_API_SECRET gerekir.\n"
            "Canli `.env` mainnet anahtarlari guvenlik icin bilerek okunmaz.\n"
            "Anahtarsiz baglanti ve sembol filtresi testi icin `--public-check` kullanin.",
            file=sys.stderr,
        )
        return 2

    return run_full_testnet_cycle(
        symbol=args.symbol,
        api_key=args.api_key,
        api_secret=args.api_secret,
        include_limit_test=args.include_limit_test,
    )


if __name__ == "__main__":
    raise SystemExit(main())
