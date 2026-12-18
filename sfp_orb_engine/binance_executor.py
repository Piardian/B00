"""
🌺 Begonya 00 - Binance Canlı & Testnet İcraat Köprüsü (Binance Execution Bridge)
Kripto SFP ve ORB sinyallerini Binance USDT-M Vadeli İşlemler (Futures) üzerinde
otonom olarak icra eden, sabit %5 risk alan, kaldıracı otomatik hesaplayan,
sadece izole marjin kullanan ve ilk TP'de %50 kâr alıp stopu Break-Even'a çeken icraat motoru.
"""

import os
import time
import uuid
import hmac
import hashlib
import json
import shutil
import logging
import math
from decimal import Decimal, ROUND_DOWN, ROUND_HALF_UP, InvalidOperation
from typing import Dict, Any, List, Optional, Tuple
from urllib.parse import urlencode
import requests
from pathlib import Path

from .config import (
    DATA_DIR,
    BINANCE_API_KEY,
    BINANCE_API_SECRET,
    BINANCE_TESTNET,
    BINANCE_LIVE_TRADING,
    BINANCE_MARKET_TYPE,
    BINANCE_AUTO_LEVERAGE,
    BINANCE_DEFAULT_LEVERAGE,
    BINANCE_MAX_LEVERAGE,
    BINANCE_RISK_PER_TRADE_USD,
    BINANCE_MAX_RISK_USD,
    BINANCE_RISK_PERCENT,
    BINANCE_USE_PERCENT_RISK,
    MAX_ACTIVE_CRYPTO_TRADES,
    MAX_TOTAL_CRYPTO_TRADES,
    SFP_RR_TARGET_1,
    SFP_RR_TARGET_2,
    SFP_MIN_RR_TARGET_2,
    TP2_CLOSE_RATIO,
    is_crypto,
    CRYPTO_SYMBOLS,
)
from .binance_entry_lock import check_binance_entry_capacity, serialize_binance_entry

logger = logging.getLogger("Begonya00.BinanceExecutor")

BINANCE_ORDERS_FILE = DATA_DIR / "binance_orders.json"
BINANCE_CACHE_FILE = DATA_DIR / "binance_exchange_info_cache.json"


class BinanceExecutor:
    """
    Binance USDT-M Futures Otonom Emir İcraat Motoru.
    
    Özellikler:
    - YALNIZCA USDT-M Vadeli İşlemler (Futures) cüzdan bakiyesini kullanır.
    - Spot, Margin, Funding veya Earn cüzdanlarına KESİNLİKLE DOKUNMAZ, transfer veya satış yapmaz.
    - Tüm pozisyonlar YALNIZCA İZOLE (ISOLATED) modda açılır (Cross marjin yasaktır).
    - Sabit %5 risk alır (100$ bakiye için tam 5.0$ risk).
    - Kaldıracı SL mesafesine ve marjin hedefine göre otomatik hesaplar.
    - Likidasyon fiyatının SL'den önce tetiklenmesini matematiksel olarak engeller.
    - TP1'de %50 kâr alır ve kalan pozisyonun stopunu derhal Giriş Seviyesine (BE) çeker.
    - İşlem kapandığında Binance üzerindeki tüm artık emirleri otomatik temizler.
    """

    def __init__(
        self,
        api_key: Optional[str] = None,
        api_secret: Optional[str] = None,
        testnet: Optional[bool] = None,
        live_trading: Optional[bool] = None,
    ):
        self.api_key = api_key if api_key is not None else BINANCE_API_KEY
        self.api_secret = api_secret if api_secret is not None else BINANCE_API_SECRET
        self.testnet = testnet if testnet is not None else BINANCE_TESTNET
        self.live_trading = live_trading if live_trading is not None else BINANCE_LIVE_TRADING
        self.market_type = "futures"  # SADECE USDT-M Vadeli İşlemler

        # Binance USDT-M Futures API Endpoints
        self.base_url = (
            "https://testnet.binancefuture.com"
            if self.testnet
            else "https://fapi.binance.com"
        )

        self.session = requests.Session()
        self.session.headers.update({
            "X-MBX-APIKEY": self.api_key,
            "User-Agent": "Begonya00-AutonomousTrader/1.0",
        })

        self.time_offset: int = 0
        self.symbol_filters: Dict[str, Dict[str, Any]] = {}
        self.leverage_brackets: Dict[str, int] = {}
        self.storage_corrupt: bool = False
        self._replace_intents: Dict[str, Dict[str, Any]] = {}
        self._ip_blocked: bool = False
        self._ip_recovery_pending: bool = False
        self.orders: List[Dict[str, Any]] = self._load_orders()
        self._last_known_balance: Optional[Dict[str, Any]] = None

        try:
            from .telegram_notifier import TelegramNotifier
            self.notifier = TelegramNotifier()
        except Exception:
            self.notifier = None

        # Sunucu zaman farkını ve sembol kurallarını başlat
        self._sync_server_time()
        self._load_and_cache_exchange_info()
        self._load_leverage_brackets()

    def is_configured(self) -> bool:
        """API anahtarlarının tanımlı ve geçerli olup olmadığını denetler."""
        return bool(self.api_key and self.api_secret and len(self.api_key) > 10 and len(self.api_secret) > 10)

    def _notify(self, title: str, message: str):
        """Telegram bildirimi göndermek için güvenli yardımcı metot."""
        if self.notifier and self.notifier.is_configured():
            try:
                self.notifier.send_binance_update(title, message)
            except Exception:
                pass

    def _sync_server_time(self):
        """Yerel saat sapmasını önlemek için Binance sunucu saati ile eşitleme yapar."""
        try:
            r = requests.get(f"{self.base_url}/fapi/v1/time", timeout=5)
            if r.status_code == 200:
                server_time = int(r.json().get("serverTime", 0))
                local_time = int(time.time() * 1000)
                self.time_offset = server_time - local_time
                logger.debug(f"Binance saat farkı eşitlendi: {self.time_offset} ms")
        except Exception as e:
            logger.warning(f"Binance sunucu saati senkronizasyon uyarısı: {e}")
            self.time_offset = 0

    def _get_timestamp(self) -> int:
        return int(time.time() * 1000) + self.time_offset

    def _sign(self, params: Dict[str, Any]) -> str:
        query_string = urlencode(params)
        signature = hmac.new(
            self.api_secret.encode("utf-8"),
            query_string.encode("utf-8"),
            hashlib.sha256
        ).hexdigest()
        return signature

    def _query_submitted_order_before_retry(
        self, endpoint: str, params: Optional[Dict[str, Any]], timeout: int
    ) -> Tuple[str, Optional[Dict[str, Any]]]:
        """POST belirsizliği (timeout/5xx) sonrası tekrar denemeden önce borsadaki istemci emrini sorgular."""
        if not params or not self.is_configured():
            return ("UNCERTAIN", None)

        if endpoint == "/fapi/v1/order" and params.get("newClientOrderId"):
            q_endpoint = "/fapi/v1/order"
            q_params: Dict[str, Any] = {"origClientOrderId": params["newClientOrderId"]}
            if params.get("symbol"):
                q_params["symbol"] = params["symbol"]
        elif endpoint == "/fapi/v1/algoOrder" and params.get("clientAlgoId"):
            q_endpoint = "/fapi/v1/algoOrder"
            q_params = {"clientAlgoId": params["clientAlgoId"]}
            if params.get("symbol"):
                q_params["symbol"] = params["symbol"]
        else:
            return ("UNCERTAIN", None)

        q_params["timestamp"] = self._get_timestamp()
        q_params["recvWindow"] = 5000
        q_params["signature"] = self._sign(q_params)
        q_url = f"{self.base_url}{q_endpoint}"

        try:
            q_resp = self.session.get(q_url, params=q_params, timeout=timeout)
            status_code = getattr(q_resp, "status_code", None)
            if not isinstance(status_code, int):
                return ("UNCERTAIN", None)
            q_data = q_resp.json()
            if status_code == 200 and isinstance(q_data, dict) and ("orderId" in q_data or "algoId" in q_data):
                return ("CONFIRMED", q_data)
            if 400 <= status_code < 500 and isinstance(q_data, dict):
                code = q_data.get("code")
                msg = str(q_data.get("msg", "")).lower()
                if code in (-2013, -2011, -2026) or "does not exist" in msg:
                    return ("NOT_FOUND", q_data)
            return ("UNCERTAIN", None)
        except Exception as exc:
            logger.warning(f"Tekrar öncesi emir sorgusu başarısız ({q_endpoint}): {exc}")
            return ("UNCERTAIN", None)

    def _request(
        self,
        method: str,
        endpoint: str,
        params: Optional[Dict[str, Any]] = None,
        signed: bool = False,
        timeout: int = 10,
        retries: int = 3
    ) -> Dict[str, Any]:
        """İmzalı veya imzasız Binance Futures REST API çağrısı gerçekleştirir (idempotent POST korumalı)."""
        url = f"{self.base_url}{endpoint}"
        last_exc = None
        upper_method = method.upper()
        is_order_post = upper_method == "POST" and endpoint in {"/fapi/v1/order", "/fapi/v1/algoOrder"}
        prior_ambiguous = False

        for attempt in range(1, retries + 1):
            if prior_ambiguous and is_order_post:
                q_status, q_data = self._query_submitted_order_before_retry(endpoint, params, timeout)
                if q_status == "CONFIRMED" and q_data is not None:
                    logger.info(f"✅ Belirsiz POST borsada teyit edildi ({endpoint}): {q_data.get('orderId') or q_data.get('algoId')}")
                    return q_data
                if q_status == "UNCERTAIN":
                    logger.critical(f"🚨 [BELİRSİZ EMİR DURUMU] {endpoint} yanıt alınamadı ve sorgu doğrulanamadı; çift emri önlemek için tekrar edilmiyor.")
                    return {
                        "error": "AMBIGUOUS_ORDER_STATUS",
                        "uncertain": True,
                        "detail": str(last_exc or "Önceki POST sonucu doğrulanamadı."),
                    }

            req_params = dict(params or {})
            if signed:
                if not self.is_configured():
                    return {"error": "UNCONFIGURED_CREDENTIALS", "msg": "Binance API key veya secret tanımlanmamış."}
                req_params["timestamp"] = self._get_timestamp()
                req_params["recvWindow"] = 5000
                req_params["signature"] = self._sign(req_params)

            try:
                if upper_method == "GET":
                    resp = self.session.get(url, params=req_params, timeout=timeout)
                elif upper_method == "POST":
                    resp = self.session.post(url, data=req_params, timeout=timeout)
                elif upper_method == "DELETE":
                    resp = self.session.delete(url, params=req_params, timeout=timeout)
                else:
                    raise ValueError(f"Desteklenmeyen HTTP metodu: {method}")

                data = resp.json()
                status_code = getattr(resp, "status_code", 200)
                if status_code >= 500:
                    last_exc = f"HTTP_{status_code}: {data}"
                    prior_ambiguous = True
                    if attempt < retries:
                        time.sleep(1.0 * attempt)
                        continue
                    return {"error": f"HTTP_{status_code}", "raw": data, "uncertain": is_order_post}
                if status_code >= 400:
                    if isinstance(data, dict) and data.get("code") == -2015:
                        self._ip_blocked = True
                    logger.error(f"Binance API Hatası [{status_code}] {endpoint}: {data}")
                    return {"error": f"HTTP_{status_code}", "raw": data}
                if signed and self._ip_blocked:
                    self._ip_blocked = False
                    self._ip_recovery_pending = True
                return data
            except Exception as exc:
                last_exc = exc
                prior_ambiguous = True
                if attempt < retries:
                    time.sleep(1.0 * attempt)
                    continue

        if prior_ambiguous and is_order_post:
            q_status, q_data = self._query_submitted_order_before_retry(endpoint, params, timeout)
            if q_status == "CONFIRMED" and q_data is not None:
                return q_data

        logger.error(f"Binance API İstek Hatası ({endpoint}) [{retries} deneme]: {last_exc}")
        err_out: Dict[str, Any] = {"error": "REQUEST_EXCEPTION", "detail": str(last_exc)}
        if is_order_post:
            err_out["uncertain"] = True
        return err_out

    def _load_and_cache_exchange_info(self):
        """Borsa kurallarını (tickSize, stepSize, minQty, minNotional) önbelleğe alır."""
        try:
            r = requests.get(f"{self.base_url}/fapi/v1/exchangeInfo", timeout=10)
            if r.status_code == 200:
                data = r.json()
                symbols_data = data.get("symbols", [])
                for s in symbols_data:
                    sym = s.get("symbol")
                    if not sym or s.get("status") not in ["TRADING", None]:
                        continue
                    filters = {f["filterType"]: f for f in s.get("filters", [])}
                    price_filter = filters.get("PRICE_FILTER", {})
                    lot_filter = filters.get("LOT_SIZE", {})
                    notional_filter = filters.get("MIN_NOTIONAL", {}) or filters.get("NOTIONAL", {})

                    tick_str = str(price_filter.get("tickSize", "0.01"))
                    step_str = str(lot_filter.get("stepSize", "0.001"))
                    tick_size = float(tick_str)
                    step_size = float(step_str)
                    min_qty = float(lot_filter.get("minQty", 0.001))
                    min_notional = float(notional_filter.get("notional", 5.0))

                    self.symbol_filters[sym] = {
                        "tick_size": tick_size,
                        "tick_size_str": tick_str,
                        "step_size": step_size,
                        "step_size_str": step_str,
                        "min_qty": min_qty,
                        "min_notional": min_notional,
                        "price_precision": s.get("pricePrecision", 2),
                        "quantity_precision": s.get("quantityPrecision", 3),
                    }
                try:
                    tmp_cache = BINANCE_CACHE_FILE.with_suffix(".tmp")
                    tmp_cache.write_text(json.dumps(self.symbol_filters, indent=2), encoding="utf-8")
                    os.replace(tmp_cache, BINANCE_CACHE_FILE)
                except Exception:
                    pass
                logger.info(f"Binance {len(self.symbol_filters)} vadeli işlem sembol filtresi önbelleğe alındı.")
                return
        except Exception as e:
            logger.warning(f"Binance exchangeInfo canlı çekilemedi: {e}")

        if BINANCE_CACHE_FILE.exists():
            try:
                self.symbol_filters = json.loads(BINANCE_CACHE_FILE.read_text(encoding="utf-8"))
                logger.info("Binance filtreleri disk önbelleğinden yüklendi.")
            except Exception:
                pass

    def _load_leverage_brackets(self):
        """Her sembol için Binance Futures Tier-1 maksimum kaldıraç sınırını önbelleğe alır."""
        if not (self.live_trading and self.is_configured()):
            return
        try:
            resp = self._request("GET", "/fapi/v1/leverageBracket", signed=True)
            if isinstance(resp, list):
                for item in resp:
                    sym = item.get("symbol")
                    brackets = item.get("brackets") or []
                    if sym and brackets:
                        max_lev = int(brackets[0].get("initialLeverage", BINANCE_MAX_LEVERAGE))
                        self.leverage_brackets[sym] = max_lev
        except Exception as e:
            logger.warning(f"Kaldıraç dilimleri (leverageBracket) okunamadı: {e}")

    def consume_ip_recovery(self) -> bool:
        """IP/API -2015 engeli sonrası ilk başarılı dönüşte bir kez True döner ve kaldıraç tablosunu yeniler."""
        if not self._ip_recovery_pending:
            return False
        self._ip_recovery_pending = False
        self._load_leverage_brackets()
        return True

    def get_max_leverage(self, binance_symbol: str) -> int:
        if not self.leverage_brackets and self.live_trading and self.is_configured():
            self._load_leverage_brackets()
        if binance_symbol in self.leverage_brackets:
            return max(1, int(self.leverage_brackets[binance_symbol]))
        return BINANCE_MAX_LEVERAGE

    def map_symbol(self, symbol: str) -> Optional[Tuple[str, float]]:
        """
        Begonya sembolünü Binance Futures sembolüne ve fiyat çarpanına dönüştürür.
        Örnek:
        'BTC/USD' -> ('BTCUSDT', 1.0)
        'PEPE/USD' -> ('1000PEPEUSDT', 1000.0)
        """
        if not is_crypto(symbol):
            return None

        clean = symbol.replace("/", "").replace("-", "").upper()
        if clean.endswith("USD") and not clean.endswith("USDT"):
            base = clean[:-3]
        elif clean.endswith("USDT"):
            base = clean[:-4]
        else:
            base = clean

        direct_sym = f"{base}USDT"
        if direct_sym in self.symbol_filters:
            return (direct_sym, 1.0)

        multiplier_sym = f"1000{base}USDT"
        if multiplier_sym in self.symbol_filters:
            return (multiplier_sym, 1000.0)

        return (direct_sym, 1.0)

    def _load_orders(self) -> List[Dict[str, Any]]:
        if BINANCE_ORDERS_FILE.exists():
            try:
                data = json.loads(BINANCE_ORDERS_FILE.read_text(encoding="utf-8"))
                if not isinstance(data, list):
                    raise ValueError("binance_orders.json liste değil")
                return data
            except Exception as exc:
                self.storage_corrupt = True
                backup = BINANCE_ORDERS_FILE.with_suffix(f".corrupt.{int(time.time())}.json")
                try:
                    shutil.copy2(BINANCE_ORDERS_FILE, backup)
                except Exception:
                    pass
                logger.critical(f"🚨 [KRİTİK] {BINANCE_ORDERS_FILE} bozuk ({exc}); yedek={backup}")
        return []

    def _save_orders(self):
        if self.storage_corrupt and not self.orders and BINANCE_ORDERS_FILE.exists():
            logger.critical("🚨 Bozuk binance_orders.json üzerine boş liste yazılması engellendi.")
            return
        try:
            tmp_path = BINANCE_ORDERS_FILE.with_suffix(".tmp")
            tmp_path.write_text(json.dumps(self.orders, indent=2, default=str), encoding="utf-8")
            for attempt in range(5):
                try:
                    os.replace(tmp_path, BINANCE_ORDERS_FILE)
                    return
                except PermissionError:
                    time.sleep(0.05)
            BINANCE_ORDERS_FILE.write_text(json.dumps(self.orders, indent=2, default=str), encoding="utf-8")
        except Exception as e:
            logger.warning(f"Binance emirleri kaydedilemedi: {e}")

    @staticmethod
    def _quantize_decimal(val: float, step_val: float, step_str: Optional[str], rounding) -> Decimal:
        try:
            raw_step = str(step_str).strip() if step_str not in (None, "") else str(step_val)
            step_d = Decimal(raw_step)
            if step_d <= 0:
                raise InvalidOperation("non-positive step")
            val_d = Decimal(str(val))
            units = (val_d / step_d).to_integral_value(rounding=rounding)
            quantized = units * step_d
            exp = step_d.normalize().as_tuple().exponent
            if exp < 0:
                quantized = quantized.quantize(Decimal(10) ** exp)
            else:
                quantized = quantized.quantize(Decimal("1"))
            return quantized
        except (InvalidOperation, ZeroDivisionError, ValueError):
            return Decimal(str(round(float(val), 4)))

    def _api_price(self, binance_symbol: str, price: float) -> str:
        filt = self.symbol_filters.get(binance_symbol, {})
        dec = self._quantize_decimal(price, filt.get("tick_size", 0.01), filt.get("tick_size_str"), ROUND_HALF_UP)
        return format(dec, "f")

    def _api_qty(self, binance_symbol: str, qty: float) -> str:
        filt = self.symbol_filters.get(binance_symbol, {})
        dec = self._quantize_decimal(qty, filt.get("step_size", 0.001), filt.get("step_size_str"), ROUND_DOWN)
        return format(dec, "f")

    def format_price(self, binance_symbol: str, price: float) -> float:
        return float(self._api_price(binance_symbol, price))

    def format_quantity(self, binance_symbol: str, qty: float) -> float:
        return float(self._api_qty(binance_symbol, qty))

    def get_account_balance(self, require_fresh: bool = True) -> Dict[str, Any]:
        """
        KULLANICI KORUMA KURALI 1:
        YALNIZCA Binance USDT-M Vadeli İşlemler (Futures) cüzdanındaki kullanılabilir USDT bakiyesini çeker.
        Spot, Margin, Funding veya Earn cüzdanlarına KESİNLİKLE DOKUNMAZ.
        """
        if not self.is_configured():
            # Simülasyon varsayılanı: 100.0 USDT
            return {"available_usdt": 100.0, "total_wallet_balance": 100.0, "simulated": True, "valid": True}

        resp = self._request("GET", "/fapi/v2/balance", signed=True)
        if isinstance(resp, list):
            for asset in resp:
                if asset.get("asset") == "USDT":
                    avail = float(asset.get("availableBalance", 0.0))
                    total = float(asset.get("balance", 0.0))
                    bal = {
                        "available_usdt": avail,
                        "total_wallet_balance": total,
                        "simulated": False,
                        "valid": True,
                    }
                    self._last_known_balance = bal
                    return bal

        if not require_fresh and hasattr(self, "_last_known_balance") and self._last_known_balance:
            logger.warning(
                f"Binance Futures bakiyesi anlık çekilemedi, son bilinen geçerli bakiye kullanılıyor: "
                f"{self._last_known_balance['available_usdt']} USDT"
            )
            return {**self._last_known_balance, "stale": True}

        logger.warning("Binance Futures güncel USDT bakiyesi okunamadı, güvenlik gereği 0/geçersiz kabul edildi.")
        return {"available_usdt": 0.0, "total_wallet_balance": 0.0, "simulated": False, "valid": False}

    def ensure_isolated_margin(self, binance_symbol: str) -> bool:
        """
        KULLANICI KORUMA KURALI 2:
        Pozisyon açılmadan önce marjin tipinin KESİNLİKLE İZOLE (ISOLATED) olmasını zorunlu kılar.
        Cross marjine asla izin verilmez; böylece sadece pozisyona ayrılan marjin riske girer.
        """
        if not self.is_configured() or not self.live_trading:
            return True

        try:
            resp = self._request("POST", "/fapi/v1/marginType", params={
                "symbol": binance_symbol,
                "marginType": "ISOLATED",
            }, signed=True)
            if isinstance(resp, dict) and "error" not in resp:
                return True
            raw_code = resp.get("raw", {}).get("code") if isinstance(resp, dict) else None
            if raw_code == -4046:
                return True

            # Herhangi bir başka yanıtta borsadan mevcut marjin modunu doğrula
            risk_resp = self._request("GET", "/fapi/v2/positionRisk", params={"symbol": binance_symbol}, signed=True)
            if isinstance(risk_resp, list):
                for pos in risk_resp:
                    if pos.get("symbol") == binance_symbol:
                        mtype = str(pos.get("marginType") or "").lower()
                        if mtype == "isolated":
                            return True
                        logger.error(f"❌ {binance_symbol} İZOLE marjin teyit edilemedi (marginType={mtype}, resp={resp})")
                        return False

            logger.error(f"❌ {binance_symbol} İZOLE marjin ayarlama hatası: {resp}")
            return False
        except Exception as e:
            logger.error(f"❌ {binance_symbol} İZOLE marjin kontrol hatası: {e}")
            return False

    def set_leverage(self, binance_symbol: str, leverage: int) -> bool:
        """Belirtilen sembol için otomatik hesaplanan kaldıracı ayarlar."""
        if not self.is_configured() or not self.live_trading:
            return True

        try:
            resp = self._request("POST", "/fapi/v1/leverage", params={
                "symbol": binance_symbol,
                "leverage": leverage,
            }, signed=True)
            if "leverage" in resp:
                logger.info(f"⚡ {binance_symbol} kaldıracı {resp['leverage']}x olarak ayarlandı.")
                return True
            logger.warning(f"Kaldıraç yanıtı ({binance_symbol}): {resp}")
            return False
        except Exception as e:
            logger.error(f"Kaldıraç ayarlama hatası ({binance_symbol} -> {leverage}x): {e}")
            return False

    def calculate_sizing_and_leverage(
        self,
        binance_symbol: str,
        entry: float,
        stop_loss: float,
        price_scale: float = 1.0,
        risk_multiplier: float = 1.0,
    ) -> Dict[str, Any]:
        """
        KULLANICI KORUMA KURALI 4 & 5:
        - Sabit %5 Risk (100$ bakiye için tam 5.0$ kayıp riski).
        - Kaldıraç otomatik hesaplanır:
          1. Likidasyon güvenliği: Likidasyon fiyatı Stop Loss mesafesinden en az %40 daha uzakta kalacak şekilde kaldıraç üst sınırı belirlenir.
          2. Marjin hedefi: Bakiyenin yaklaşık %20-25'i (~$20) marjine bağlanır, kalanı cüzdanda güvende kalır.
          3. Sonuç: Fiyat SL'e değerse kayıp KESİNLİKLE $5.00 olur.
        """
        scaled_entry = entry * price_scale
        scaled_sl = stop_loss * price_scale
        sl_distance = abs(scaled_entry - scaled_sl)

        if sl_distance <= 0 or scaled_entry <= 0:
            return {"valid": False, "reason": "SL mesafesi veya giriş geçersiz."}

        sl_pct = sl_distance / scaled_entry

        # Futures Cuzdanindaki Toplam Bakiye ve Kullanilabilir Bakiyeyi Oku (Taze bakiye zorunlu!)
        try:
            balance_info = self.get_account_balance(require_fresh=True)
        except TypeError:
            balance_info = self.get_account_balance()
        if balance_info.get("valid") is False:
            return {"valid": False, "reason": "Binance Futures güncel bakiye okunamadı; güvenli boyutlandırma yapılamadı."}
        avail_balance = float(balance_info.get("available_usdt", 0.0))
        total_equity = float(balance_info.get("total_wallet_balance", 0.0))
        if total_equity < 10.0:
            return {"valid": False, "reason": f"Toplam Futures bakiye ({total_equity:.2f} USDT) işlem alt sınırının (<10 USDT) altında."}

        # KULLANICI KESIN KURALI:
        # Bakiye 100$ altıysa %5 oransal risk; 100$ ve üstünde komisyon+kayma dahil MAX $5.00 tavanı geçilmez!
        if BINANCE_USE_PERCENT_RISK:
            raw_risk_budget = total_equity * (BINANCE_RISK_PERCENT / 100.0)
        else:
            raw_risk_budget = BINANCE_RISK_PER_TRADE_USD

        max_total_loss_usd = min(BINANCE_MAX_RISK_USD, round(raw_risk_budget, 2))
        # Gerçek Binance Futures taker giriş (%0.05) + taker çıkış (%0.05) = %0.10 + %0.01 kayma payı (%0.11) ve $0.05 tampon:
        # Eski -$0.10 ve %0.15 çifte kesintisine göre risk bütçesini korur, dar stoplarda da marjin uyumunu bozmaz.
        target_budget = max(0.5, max_total_loss_usd - 0.05) if max_total_loss_usd > 1.0 else max_total_loss_usd
        fee_slip_per_unit = scaled_entry * 0.0011
        effective_unit_risk = sl_distance + fee_slip_per_unit

        # Pozisyon Adedi (Quantity): Fiyat SL + Tahmini Komisyon/Kayma <= max_total_loss_usd
        raw_quantity = target_budget / effective_unit_risk

        filt = self.symbol_filters.get(binance_symbol, {})
        step_size = filt.get("step_size", 0.001)
        min_qty = filt.get("min_qty", 0.001)
        min_notional = filt.get("min_notional", 5.0)

        formatted_qty = self.format_quantity(binance_symbol, raw_quantity)
        notional = formatted_qty * scaled_entry

        # Asgari Notional (Min 5 USDT) Denetimi
        if notional < min_notional:
            min_needed_qty = (min_notional * 1.05) / scaled_entry
            formatted_qty = self.format_quantity(binance_symbol, max(min_needed_qty, min_qty))
            notional = formatted_qty * scaled_entry

        if formatted_qty < min_qty:
            return {"valid": False, "reason": f"Hesaplanan adet ({formatted_qty}) asgari miktardan ({min_qty}) küçük."}

        # Kesin -$5.00 Tavan Kontrolü (tahmini %0.10 giriş+çıkış taker komisyonu dahil, yuvarlama kayması yok)
        def _calc_total_loss_exact(q: float) -> float:
            return (q * sl_distance) + (q * scaled_entry * 0.0010)

        def _calc_total_loss(q: float) -> float:
            return round(_calc_total_loss_exact(q), 2)

        while formatted_qty - step_size >= min_qty and _calc_total_loss_exact(formatted_qty) > max_total_loss_usd + 1e-9:
            cand = self.format_quantity(binance_symbol, formatted_qty - step_size)
            if cand >= min_qty and (cand * scaled_entry) >= min_notional:
                formatted_qty = cand
                notional = formatted_qty * scaled_entry
            else:
                break

        est_total_loss_exact = _calc_total_loss_exact(formatted_qty)
        est_total_loss = round(est_total_loss_exact, 2)
        if est_total_loss_exact > max_total_loss_usd + 1e-9:
            return {
                "valid": False,
                "reason": f"Asgari kontratta bile SL toplam kaybı (${est_total_loss:.2f}) ${max_total_loss_usd:.2f} sınırını aşıyor.",
            }
        effective_risk_usd = est_total_loss

        # OTOMATİK KALDIRAÇ HESAPLAMA (Otomatik Kaldıraç Motoru)
        # 1. Kural: Likidasyon Kalkanı. İzole modda likidasyon mesafesi ~ (1 / Kaldıraç) oranındadır.
        #    Likidasyonun SL'den önce vurmaması için: 1/L >= 1.4 * sl_pct => L <= 0.70 / sl_pct
        max_safe_liq_leverage = math.floor(0.70 / sl_pct) if sl_pct > 0 else 20

        # 2. Kural: Hedef Marjin Kalkanı (Bakiyenin %20-25'ini marjin olarak bağla, örn. $20)
        target_margin = max(10.0, total_equity * 0.20)
        ideal_leverage = math.ceil(notional / target_margin) if target_margin > 0 else 5

        # Kaldıraç Sınırlandırması (Sembol Borsa Limiti, BINANCE_MAX_LEVERAGE veya Güvenli Likidasyon Sınırı)
        symbol_max_lev = self.get_max_leverage(binance_symbol)
        max_allowed_lev = min(BINANCE_MAX_LEVERAGE, symbol_max_lev, max(2, max_safe_liq_leverage))
        min_lev = 1 if max_allowed_lev < 2 else 2
        leverage = max(min_lev, min(ideal_leverage, max_allowed_lev))

        # Gerekli Marjin Hesabı
        margin_required = notional / leverage

        # Bakiye Yeterlilik Kontrolü & Uyarlanabilir Marjin Uyumu (Adaptive Margin Fit)
        if self.live_trading and avail_balance < margin_required:
            if avail_balance >= max(8.0, margin_required * 0.50):
                usable_margin = avail_balance * 0.94
                fitted_notional = usable_margin * leverage
                fitted_qty = self.format_quantity(binance_symbol, fitted_notional / scaled_entry)
                if fitted_qty >= min_qty and (fitted_qty * scaled_entry) >= min_notional and _calc_total_loss_exact(fitted_qty) <= max_total_loss_usd + 1e-9:
                    formatted_qty = fitted_qty
                    notional = formatted_qty * scaled_entry
                    margin_required = notional / leverage
                    effective_risk_usd = _calc_total_loss(formatted_qty)
                    logger.info(
                        f"⚖️ [ADAPTIVE MARGIN FIT] {binance_symbol} bakiyeye ({avail_balance:.2f} USDT) uyarlandı: "
                        f"Yeni Marjin: {margin_required:.2f} USDT | Tahmini SL Riski (Komisyon Dahil): ${effective_risk_usd:.2f}"
                    )
                else:
                    return {
                        "valid": False,
                        "reason": f"Yetersiz Bakiye (Min. kontrat sığmadı): Gerekli marjin {margin_required:.2f} USDT, mevcut {avail_balance:.2f} USDT.",
                    }
            else:
                return {
                    "valid": False,
                    "reason": f"Yetersiz Bakiye: Gerekli marjin {margin_required:.2f} USDT, mevcut {avail_balance:.2f} USDT.",
                }

        expected_loss_at_sl = _calc_total_loss(formatted_qty)

        return {
            "valid": True,
            "quantity": formatted_qty,
            "notional": round(notional, 2),
            "leverage": leverage,
            "margin_required": round(margin_required, 2),
            "effective_risk_usd": effective_risk_usd,
            "expected_loss_at_sl": expected_loss_at_sl,
            "sl_pct_display": f"{sl_pct * 100:.2f}%",
            "scaled_entry": self.format_price(binance_symbol, scaled_entry),
            "scaled_sl": self.format_price(binance_symbol, scaled_sl),
            "available_usdt": avail_balance,
        }

    @staticmethod
    def _reanchor_tp_levels(
        direction: str,
        actual_entry: float,
        actual_sl: float,
        orig_entry: float,
        orig_sl: float,
        orig_tp1: float,
        orig_tp2: float,
        tp2_source: Optional[str] = None,
    ) -> Tuple[float, float]:
        """Re-anchors TP1/TP2 to preserve planned R-multiples relative to actual entry/SL.
        When TP2 comes from an active 15m liquidity pool (`LIQUIDITY_POOL_15M`), keep the exact
        pool price anchored on the chart as long as slippage leaves >= `SFP_MIN_RR_TARGET_2` (2.0R).
        """
        if (
            actual_entry <= 0
            or actual_sl <= 0
            or (abs(actual_entry - orig_entry) <= 1e-12 and abs(actual_sl - orig_sl) <= 1e-12)
        ):
            return orig_tp1, orig_tp2
        actual_risk = abs(actual_entry - actual_sl)
        orig_risk = abs(orig_entry - orig_sl)
        if actual_risk <= 0 or orig_risk <= 0:
            return orig_tp1, orig_tp2
        sign = 1.0 if direction == "LONG" else -1.0
        tp1_r = (abs(orig_tp1 - orig_entry) / orig_risk) if orig_tp1 > 0 else SFP_RR_TARGET_1
        tp2_r = (abs(orig_tp2 - orig_entry) / orig_risk) if orig_tp2 > 0 else SFP_RR_TARGET_2
        new_tp1 = (actual_entry + sign * actual_risk * tp1_r) if orig_tp1 > 0 else orig_tp1

        if tp2_source == "LIQUIDITY_POOL_15M" and orig_tp2 > 0:
            eff_tp2_r = (
                (orig_tp2 - actual_entry) / actual_risk
                if direction == "LONG"
                else (actual_entry - orig_tp2) / actual_risk
            )
            if eff_tp2_r >= SFP_MIN_RR_TARGET_2:
                new_tp2 = orig_tp2
            else:
                new_tp2 = actual_entry + sign * actual_risk * tp2_r
        else:
            new_tp2 = (actual_entry + sign * actual_risk * tp2_r) if orig_tp2 > 0 else orig_tp2

        if orig_tp1 > 0 and new_tp1 <= 0:
            new_tp1 = orig_tp1
        if orig_tp2 > 0 and new_tp2 <= 0:
            new_tp2 = orig_tp2
        return new_tp1, new_tp2

    def _scaled_reanchored_tps(
        self,
        binance_symbol: str,
        price_scale: float,
        direction: str,
        scaled_entry: float,
        scaled_sl: float,
        orig_entry: float,
        orig_sl: float,
        orig_tp1: float,
        orig_tp2: float,
        tp2_source: Optional[str] = None,
    ) -> Tuple[float, float]:
        adj_tp1, adj_tp2 = self._reanchor_tp_levels(
            direction,
            scaled_entry / price_scale,
            scaled_sl / price_scale,
            orig_entry,
            orig_sl,
            orig_tp1,
            orig_tp2,
            tp2_source=tp2_source,
        )
        return (
            self.format_price(binance_symbol, adj_tp1 * price_scale),
            self.format_price(binance_symbol, adj_tp2 * price_scale),
        )

    @serialize_binance_entry
    def execute_signal(
        self,
        signal: Dict[str, Any],
        macro_eval: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """
        Onaylanmış bir kripto sinyalini Binance USDT-M Vadeli İşlemler üzerinde işleme alır.
        """
        symbol = signal.get("symbol")
        direction = signal.get("direction", "").upper()
        entry = float(signal.get("entry", 0.0))
        sl = float(signal.get("stop_loss", 0.0))
        tp1 = float(signal.get("tp1", 0.0))
        tp2 = float(signal.get("tp2", 0.0))
        tp2_source = signal.get("tp2_source")
        is_limit = signal.get("is_limit", True)
        risk_mult = float((macro_eval or {}).get("risk_multiplier", 1.0))

        mapping = self.map_symbol(symbol)
        if not mapping:
            return {"status": "SKIPPED_NOT_CRYPTO", "symbol": symbol}

        binance_symbol, price_scale = mapping
        if self.live_trading and self.is_configured():
            account_check = check_binance_entry_capacity(
                self,
                binance_symbol,
                min(int(MAX_ACTIVE_CRYPTO_TRADES), int(MAX_TOTAL_CRYPTO_TRADES), 4),
            )
            if account_check:
                logger.warning("Binance live entry skipped for %s: %s", binance_symbol, account_check["reason"])
                return {"status": "REJECTED_SIZING", "reason": account_check["reason"]}
        scaled_tp1 = self.format_price(binance_symbol, tp1 * price_scale)
        scaled_tp2 = self.format_price(binance_symbol, tp2 * price_scale)
        entry_side = "BUY" if direction == "LONG" else "SELL"
        exit_side = "SELL" if direction == "LONG" else "BUY"

        sizing_entry = entry
        if not is_limit and self.live_trading and self.is_configured():
            live_fut_px = self.get_futures_market_price(binance_symbol, entry_side)
            if live_fut_px is None or live_fut_px <= 0:
                reason = "Canlı Futures piyasa fiyatı okunamadı; risk aşımını önlemek için MARKET emir reddedildi."
                logger.warning(f"Binance MARKET fiyat koruması ({symbol}): {reason}")
                self._notify("⚠️ BINANCE İŞLEMİ AÇILAMADI", f"• Sembol: <b>{binance_symbol}</b> ({direction})\n• Sebep: <code>{reason}</code>")
                return {"status": "REJECTED_SIZING", "reason": reason}

            live_entry = live_fut_px / price_scale
            long = direction == "LONG"
            sl_crossed = (live_entry <= sl) if long else (live_entry >= sl)
            tp1_passed = tp1 > 0 and ((live_entry >= tp1) if long else (live_entry <= tp1))
            orig_sl_dist = abs(entry - sl)
            live_sl_dist = abs(live_entry - sl)
            live_tp1_dist = abs(tp1 - live_entry) if tp1 > 0 else orig_sl_dist

            if sl_crossed or tp1_passed:
                reason = f"Canlı Futures fiyatı ({live_entry:.6g}) SL ({sl}) veya TP1 ({tp1}) sınırını geçmiş."
                logger.warning(f"Binance giriş sınırı reddi ({symbol}): {reason}")
                self._notify("⚠️ BINANCE İŞLEMİ AÇILAMADI", f"• Sembol: <b>{binance_symbol}</b> ({direction})\n• Sebep: <code>{reason}</code>")
                return {"status": "REJECTED_SIZING", "reason": reason}

            actual_tp1_r = (live_tp1_dist / live_sl_dist) if live_sl_dist > 0 else 0.0
            if (orig_sl_dist > 0 and live_sl_dist > orig_sl_dist * 1.25) or (tp1 > 0 and actual_tp1_r < 0.80):
                # AY_SONU_GELISTIRMELER: Market girişte kayma TP1 R:R'ı bozduysa (GALA/USD sorunu),
                # piyasayı kovalamak yerine orijinal fiyata PASİF LİMİT emri olarak gir
                logger.info(
                    f"Binance giriş kayması ({binance_symbol}): actual_tp1_r={actual_tp1_r:.2f}R (<0.80R). "
                    f"Market emri yerine orijinal sinyal fiyatında PASİF LİMİT emrine dönüştürülüyor."
                )
                is_limit = True
                sizing_entry = entry
            else:
                sizing_entry = live_entry

        # Sizing ve Otomatik Kaldıraç Hesapla (MARKET girişte canlı Futures fiyatından boyutla)
        sizing = self.calculate_sizing_and_leverage(
            binance_symbol, sizing_entry, sl, price_scale=price_scale, risk_multiplier=risk_mult
        )

        if not sizing.get("valid"):
            reason = sizing.get("reason", "Bilinmeyen boyutlandırma hatası")
            logger.warning(f"Binance pozisyon boyutlandırma reddi ({symbol}): {reason}")
            self._notify(
                "⚠️ BINANCE İŞLEMİ AÇILAMADI",
                f"• Sembol: <b>{binance_symbol}</b> ({direction})\n"
                f"• Sebep: <code>{reason}</code>"
            )
            return {"status": "REJECTED_SIZING", "reason": reason}

        qty = sizing["quantity"]
        scaled_entry = sizing["scaled_entry"]
        scaled_sl = sizing["scaled_sl"]
        leverage = sizing["leverage"]
        scaled_tp1, scaled_tp2 = self._scaled_reanchored_tps(
            binance_symbol,
            price_scale,
            direction,
            scaled_entry,
            scaled_sl,
            entry,
            sl,
            tp1,
            tp2,
            tp2_source=tp2_source,
        )

        order_record = {
            "id": f"BIN_{binance_symbol[:10]}_{int(time.time())}",
            "symbol": symbol,
            "binance_symbol": binance_symbol,
            "direction": direction,
            "entry_side": entry_side,
            "exit_side": exit_side,
            "quantity": qty,
            "entry_price": scaled_entry,
            "sl_price": scaled_sl,
            "tp1_price": scaled_tp1,
            "tp2_price": scaled_tp2,
            "tp2_source": tp2_source,
            "tp2_pool_type": signal.get("tp2_pool_type"),
            "tp2_pool_price": signal.get("tp2_pool_price"),
            "is_limit": is_limit,
            "leverage": leverage,
            "margin_mode": "ISOLATED",
            "notional": sizing["notional"],
            "margin_required": sizing["margin_required"],
            "risk_usd": sizing["effective_risk_usd"],
            "live_mode": self.live_trading and self.is_configured(),
            "status": "SUBMITTED",
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "orders": {},
        }

        # SİMÜLASYON / GÖLGE MODU (API Anahtarı eksikse veya live_trading=False ise)
        if not (self.live_trading and self.is_configured()):
            logger.info(
                f"🟡 [BINANCE DRY-RUN / SHADOW] {binance_symbol} {direction} | Qty: {qty} | "
                f"Kaldıraç: {leverage}x (İzole) | Entry: {scaled_entry} | SL: {scaled_sl} | TP1: {scaled_tp1} "
                f"(Risk: ${sizing['effective_risk_usd']} [%5], Marjin: ${sizing['margin_required']} USDT)"
            )
            order_record["status"] = "SIMULATED_PENDING"
            self.orders.append(order_record)
            self._save_orders()
            if self.notifier and self.notifier.is_configured():
                try:
                    self.notifier.send_binance_update(
                        f"🟡 SİMÜLE VADELİ EMRİ (GÖLGE TESTİ)",
                        f"• Sembol: <b>{binance_symbol}</b> ({direction})\n"
                        f"• Marjin Modu: <b>İZOLE (ISOLATED)</b>\n"
                        f"• Otomatik Kaldıraç: <b>{leverage}x</b>\n"
                        f"• İşlem Adedi: <code>{qty}</code>\n"
                        f"• Giriş Seviyesi: <code>{scaled_entry}</code>\n"
                        f"• Stop Loss: <code>{scaled_sl}</code> (SL Mesafesi: {sizing['sl_pct_display']})\n"
                        f"• Hedef TP1: <code>{scaled_tp1}</code> (%50 Kâr + BE)\n"
                        f"• Hedef TP2: <code>{scaled_tp2}</code>\n"
                        f"• Sabit Risk: <b>${sizing['effective_risk_usd']} (%5.0)</b>\n"
                        f"• Ayrılan Marjin: <code>${sizing['margin_required']} USDT</code> (Bakiye: ${sizing['available_usdt']} USDT)"
                    )
                except Exception:
                    pass
            return {"status": "SIMULATED", "order": order_record}

        # CANLI İCRAAT (LIVE EXECUTION)
        try:
            logger.info(f"🚀 [BINANCE LIVE FUTURES] {binance_symbol} {direction} emri iletiliyor...")

            if getattr(self, "storage_corrupt", False):
                reason = f"{binance_symbol} yerel emir kayıt dosyası bozuk olduğu için güvenli yeni işlem kilidi aktif."
                logger.critical(reason)
                return {"status": "ENTRY_FAILED", "error": reason}

            if self.is_hedge_mode():
                reason = f"{binance_symbol} hesap Hedge Mode (dualSidePosition=true) algılandı; motor yalnızca One-Way modu destekler."
                logger.critical(reason)
                self._notify("🛑 BINANCE HEDGE MODE ENGELİ", f"• Sembol: <b>{binance_symbol}</b>\n• Sebep: <code>{reason}</code>")
                return {"status": "ENTRY_FAILED", "error": reason}

            # 1. Adım: Kesinlikle İzole Marjin Modunu Güvenceye Al (Teyit edilemezse emir açılmaz!)
            if not self.ensure_isolated_margin(binance_symbol):
                reason = f"{binance_symbol} için İZOLE marjin modu doğrulanamadı; Cross marjin riskini önlemek için işlem reddedildi."
                logger.error(reason)
                order_record["status"] = "ENTRY_FAILED"
                order_record["error"] = reason
                self.orders.append(order_record)
                self._save_orders()
                self._notify("🛑 BINANCE İZOLE MARJİN ENGELİ", f"• Sembol: <b>{binance_symbol}</b> ({direction})\n• Sebep: <code>{reason}</code>")
                return {"status": "ENTRY_FAILED", "error": reason}

            # 2. Adım: Otomatik Hesaplanmış Kaldıracı Borsa Tarafında Ayarla (Başarısızsa işlem açılmaz!)
            if not self.set_leverage(binance_symbol, leverage=leverage):
                reason = f"{binance_symbol} kaldıracı {leverage}x olarak ayarlanamadı; emir güvenliği için işlem iptal edildi."
                logger.error(reason)
                order_record["status"] = "ENTRY_FAILED"
                order_record["error"] = reason
                self.orders.append(order_record)
                self._save_orders()
                self._notify("⚠️ BINANCE KALDIRAÇ HATASI", f"• Sembol: <b>{binance_symbol}</b> ({direction})\n• Sebep: <code>{reason}</code>")
                return {"status": "ENTRY_FAILED", "error": reason}

            # 3. Adım: Ana Giriş Emrini Gönder (Post-Only Maker GTX Limit veya Market)
            entry_params = {
                "symbol": binance_symbol,
                "side": entry_side,
                "type": "LIMIT" if is_limit else "MARKET",
                "quantity": self._api_qty(binance_symbol, qty),
                "newClientOrderId": f"{order_record['id']}_ENTRY",
            }
            if is_limit:
                entry_params["price"] = self._api_price(binance_symbol, scaled_entry)
                entry_params["timeInForce"] = "GTX"  # Post-Only Maker (2 bps vs 5 bps taker)
                order_record["maker_post_only"] = True

            entry_resp = self._request("POST", "/fapi/v1/order", params=entry_params, signed=True)
            # Binance -5022: Post-Only order would immediately match as taker -> retry once 1 tick passive, then GTC fallback
            if is_limit and isinstance(entry_resp, dict) and "orderId" not in entry_resp and "-5022" in str(entry_resp):
                tick = float(self.get_symbol_filters(binance_symbol).get("tick_size", 0.0) or 0.0)
                if tick > 0:
                    nudged = (scaled_entry - tick) if entry_side == "BUY" else (scaled_entry + tick)
                    entry_params["price"] = self._api_price(binance_symbol, nudged)
                    entry_params["newClientOrderId"] = f"{order_record['id']}_ENTRY2"
                    logger.info(f"GTX -5022 sonrası 1 tick pasif Maker yeniden deneniyor: {binance_symbol} @ {entry_params['price']}")
                    entry_resp = self._request("POST", "/fapi/v1/order", params=entry_params, signed=True)
                if isinstance(entry_resp, dict) and "orderId" not in entry_resp and "-5022" in str(entry_resp):
                    entry_params["price"] = self._api_price(binance_symbol, scaled_entry)
                    entry_params["timeInForce"] = "GTC"
                    entry_params["newClientOrderId"] = f"{order_record['id']}_ENTRY3"
                    order_record["maker_post_only"] = False
                    logger.info(f"GTX -5022 devam ettiği için GTC limit fallback uygulanıyor: {binance_symbol}")
                    entry_resp = self._request("POST", "/fapi/v1/order", params=entry_params, signed=True)
            order_record["orders"]["entry"] = entry_resp

            if "orderId" not in entry_resp:
                if entry_resp.get("uncertain"):
                    pos_uncertain = self.get_open_position_amt(binance_symbol)
                    if pos_uncertain is None or pos_uncertain > 1e-8:
                        logger.critical(f"🚨 [BELİRSİZ GİRİŞ] {binance_symbol} API yanıtı belirsiz, açık/olası pozisyon korunmaya alınıyor (pos={pos_uncertain}).")
                        sl_rescue = self._place_stop_loss_algo(binance_symbol, exit_side, scaled_sl)
                        order_record["status"] = "UNPROTECTED_OPEN"
                        order_record["error"] = f"AMBIGUOUS_ENTRY: {entry_resp}"
                        order_record["orders"]["stop_loss_rescue"] = sl_rescue
                        self.orders.append(order_record)
                        self._save_orders()
                        return {
                            "status": "UNPROTECTED_OPEN",
                            "order": order_record,
                            "filled_qty": pos_uncertain or qty,
                            "error": order_record["error"],
                        }
                logger.error(f"Binance giriş emri başarısız oldu: {entry_resp}")
                order_record["status"] = "ENTRY_FAILED"
                self.orders.append(order_record)
                self._save_orders()
                self._notify(
                    "⚠️ BINANCE GİRİŞ EMRİ BAŞARISIZ",
                    f"• Sembol: <b>{binance_symbol}</b> ({direction})\n"
                    f"• Hata: <code>{entry_resp}</code>"
                )
                return {"status": "ENTRY_FAILED", "error": entry_resp}

            if not is_limit:
                fill_avg = float(entry_resp.get("avgPrice") or 0.0)
                exec_qty = float(entry_resp.get("executedQty") or 0.0)
                if fill_avg <= 0 or exec_qty <= 0:
                    ord_info = self._request(
                        "GET",
                        "/fapi/v1/order",
                        params={"symbol": binance_symbol, "orderId": entry_resp["orderId"]},
                        signed=True,
                    )
                    if isinstance(ord_info, dict):
                        if fill_avg <= 0:
                            fill_avg = float(ord_info.get("avgPrice") or 0.0)
                        if exec_qty <= 0:
                            exec_qty = float(ord_info.get("executedQty") or 0.0)
                if fill_avg > 0:
                    order_record["entry_price"] = fill_avg
                    scaled_entry = fill_avg
                    scaled_tp1, scaled_tp2 = self._scaled_reanchored_tps(
                        binance_symbol,
                        price_scale,
                        direction,
                        scaled_entry,
                        scaled_sl,
                        entry,
                        sl,
                        tp1,
                        tp2,
                        tp2_source=tp2_source,
                    )
                    order_record["tp1_price"] = scaled_tp1
                    order_record["tp2_price"] = scaled_tp2
                if exec_qty > 0:
                    qty = exec_qty
                    order_record["quantity"] = exec_qty

            # 4. Adım: İlk Stop-Loss Emrini Gönder ve MUTLAKA Doğrula (Çıplak pozisyon yasaktır!)
            sl_resp = self._place_stop_loss_algo(binance_symbol, exit_side, scaled_sl)
            if not self._is_algo_ok(sl_resp):
                logger.warning(f"⚠️ İlk SL algo emri başarısız ({binance_symbol}), tekrar deneniyor: {sl_resp}")
                time.sleep(0.25)
                sl_resp = self._place_stop_loss_algo(binance_symbol, exit_side, scaled_sl)

            order_record["orders"]["stop_loss"] = sl_resp
            if not self._is_algo_ok(sl_resp):
                logger.critical(f"🚨 [KRİTİK] {binance_symbol} Stop-Loss yerleştirilemedi: {sl_resp}")
                if not is_limit:
                    flat_ok = self._emergency_flatten(
                        binance_symbol, exit_side, "SL_PLACEMENT_FAILED",
                        f"SL yerleştirilemediği için pozisyon çıplak bırakılmadı: {sl_resp}",
                    )
                    order_record["status"] = "ENTRY_FAILED" if flat_ok else "UNPROTECTED_OPEN"
                    order_record["error"] = f"SL_PLACEMENT_FAILED: {sl_resp}"
                    self.orders.append(order_record)
                    self._save_orders()
                    if not flat_ok:
                        return {"status": "UNPROTECTED_OPEN", "order": order_record, "filled_qty": qty, "error": order_record["error"]}
                    return {"status": "ENTRY_FAILED", "error": order_record["error"]}
                else:
                    # İptal öncesi/sırası limit dolmuş olabilir! İptal et ve gerçekleşen miktar + açık pozisyon kontrolü yap
                    self._cancel_order_by_id(binance_symbol, entry_resp.get("orderId"))
                    self.cancel_open_orders(binance_symbol, order_type="LIMIT")
                    ord_chk = self._request(
                        "GET", "/fapi/v1/order",
                        params={"symbol": binance_symbol, "orderId": entry_resp.get("orderId")},
                        signed=True,
                    )
                    exec_qty = float(entry_resp.get("executedQty") or 0.0)
                    if isinstance(ord_chk, dict):
                        exec_qty = max(exec_qty, float(ord_chk.get("executedQty") or 0.0))
                    pos_amt = self.get_open_position_amt(binance_symbol)
                    has_open_fill = (exec_qty > 1e-8) or (pos_amt is None) or (pos_amt > 1e-8)
                    if has_open_fill:
                        flat_ok = self._emergency_flatten(
                            binance_symbol, exit_side, "LIMIT_SL_FAILED_FILLED",
                            f"Limit emir SL kurulurken dolduğu için pozisyon kapatılıyor (exec={exec_qty}, pos={pos_amt})",
                        )
                        order_record["filled_before_sl_cancel"] = True
                        if not flat_ok:
                            order_record["status"] = "UNPROTECTED_OPEN"
                            order_record["error"] = f"LIMIT_SL_AND_FLATTEN_FAILED: {sl_resp}"
                            self.orders.append(order_record)
                            self._save_orders()
                            return {
                                "status": "UNPROTECTED_OPEN",
                                "order": order_record,
                                "filled_qty": pos_amt if (pos_amt and pos_amt > 0) else exec_qty,
                                "error": order_record["error"],
                            }
                    order_record["status"] = "ENTRY_FAILED"
                    order_record["error"] = f"SL_PLACEMENT_FAILED: {sl_resp}"
                    self.orders.append(order_record)
                    self._save_orders()
                    return {"status": "ENTRY_FAILED", "error": order_record["error"]}

            # 5. Adım: TP1 Emri (%50 Pozisyon Kâr Al) — Yalnızca pozisyon dolduğunda (MARKET) hemen koy
            tp1_placed = True if is_limit else False
            if not is_limit:
                half_qty = self.format_quantity(binance_symbol, qty / 2.0)
                if half_qty >= self.symbol_filters.get(binance_symbol, {}).get("min_qty", 0.001):
                    tp1_params = {
                        "symbol": binance_symbol,
                        "side": exit_side,
                        "type": "LIMIT",
                        "price": self._api_price(binance_symbol, scaled_tp1),
                        "quantity": self._api_qty(binance_symbol, half_qty),
                        "reduceOnly": "true",
                        "timeInForce": "GTC",
                        "newClientOrderId": f"{order_record['id']}_TP1",
                    }
                    tp1_resp = self._request("POST", "/fapi/v1/order", params=tp1_params, signed=True)
                    if "orderId" not in tp1_resp:
                        time.sleep(0.2)
                        tp1_resp = self._request("POST", "/fapi/v1/order", params=tp1_params, signed=True)
                    order_record["orders"]["tp1"] = tp1_resp
                    if "orderId" in tp1_resp:
                        tp1_placed = True
                    else:
                        logger.warning(f"⚠️ TP1 limit emri yerleştirilemedi ({binance_symbol}); yeniden deneme kuyruğuna alındı: {tp1_resp}")
                else:
                    tp1_placed = True  # Min lot bölünemiyorsa TP1 yok (TP2/trailing çalışır)

            order_record["tp1_placed"] = tp1_placed
            order_record["tp1_status"] = "PENDING_FILL" if is_limit else ("PLACED" if tp1_placed else "RETRY_PENDING")
            order_record["status"] = "LIVE_OPEN_LIMIT" if is_limit else "LIVE_OPEN_FILLED"
            logger.info(f"✅ Binance canlı emri başarıyla iletildi: {order_record['id']} ({binance_symbol} {direction})")

            self.orders.append(order_record)
            self._save_orders()

            tp1_note = (
                f"<code>{scaled_tp1}</code> (Limit dolumunda konacak)"
                if is_limit
                else (
                    f"<code>{scaled_tp1}</code> (%50 Kâr Al + BE)"
                    if tp1_placed
                    else f"⚠️ <code>{scaled_tp1}</code> YERLEŞTİRİLEMEDİ (Sonraki döngüde denenecek)"
                )
            )
            if self.notifier and self.notifier.is_configured():
                try:
                    self.notifier.send_binance_update(
                        f"🚀 CANLI BINANCE EMRİ İLETİLDİ",
                        f"• Sembol: <b>{binance_symbol}</b> ({direction})\n"
                        f"• Marjin Modu: <b>İZOLE (ISOLATED)</b>\n"
                        f"• Otomatik Kaldıraç: <b>{leverage}x</b>\n"
                        f"• İşlem Adedi: <code>{qty}</code>\n"
                        f"• Giriş Seviyesi: <code>{scaled_entry}</code>\n"
                        f"• Stop Loss: <code>{scaled_sl}</code>\n"
                        f"• TP1: {tp1_note}\n"
                        f"• TP2: <code>{scaled_tp2}</code>\n"
                        f"• Sabit Risk: <b>${sizing['effective_risk_usd']} (%5.0)</b>\n"
                        f"• Ayrılan Marjin: <code>${sizing['margin_required']} USDT</code>"
                    )
                except Exception:
                    pass

            return {"status": "LIVE_SUBMITTED", "order": order_record, "tp1_confirmed": tp1_placed}

        except Exception as e:
            logger.error(f"Binance canlı icraat kritik hatası: {e}")
            order_record["status"] = "EXCEPTION"
            order_record["error"] = str(e)
            self.orders.append(order_record)
            self._save_orders()
            return {"status": "EXCEPTION", "error": str(e)}

    def is_hedge_mode(self) -> bool:
        """Hesabın Hedge Mode (dualSidePosition=true) olup olmadığını denetler."""
        if not (self.live_trading and self.is_configured()):
            return False
        resp = self._request("GET", "/fapi/v1/positionSide/dual", signed=True)
        return isinstance(resp, dict) and (resp.get("dualSidePosition") is True)

    def get_positions_detailed(self) -> Optional[Dict[str, Dict[str, Any]]]:
        """Sembol bazlı toplam büyüklük, yön ve giriş fiyatını döndürür (API hatasında None)."""
        if not (self.live_trading and self.is_configured()):
            return None
        resp = self._request("GET", "/fapi/v2/positionRisk", signed=True)
        if not isinstance(resp, list):
            return None
        details: Dict[str, Dict[str, Any]] = {}
        for pos in resp:
            sym = pos.get("symbol")
            if not sym:
                continue
            signed_amt = float(pos.get("positionAmt", 0.0) or 0.0)
            abs_amt = abs(signed_amt)
            cur = details.get(sym)
            if cur is None:
                cur = {
                    "amt": 0.0,
                    "net_amt": 0.0,
                    "long_amt": 0.0,
                    "short_amt": 0.0,
                    "entry_price": 0.0,
                    "mark_price": float(pos.get("markPrice", 0.0) or 0.0),
                    "direction": "LONG",
                    "hedge_rows": 0,
                }
                details[sym] = cur
            pside = str(pos.get("positionSide", "BOTH")).upper()
            if pside in ("LONG", "SHORT"):
                cur["hedge_rows"] += 1
            cur["amt"] += abs_amt
            cur["net_amt"] += signed_amt
            if pside == "LONG" or (pside == "BOTH" and signed_amt > 0):
                cur["long_amt"] += abs_amt
            elif pside == "SHORT" or (pside == "BOTH" and signed_amt < 0):
                cur["short_amt"] += abs_amt
            if abs_amt > 0:
                cur["entry_price"] = float(pos.get("entryPrice", 0.0) or cur["entry_price"] or 0.0)
                cur["mark_price"] = float(pos.get("markPrice", 0.0) or cur["mark_price"] or 0.0)
                cur["direction"] = "LONG" if (pside == "LONG" or (pside == "BOTH" and signed_amt > 0)) else "SHORT"
        return details

    def get_all_positions_map(self) -> Optional[Dict[str, float]]:
        """Tum Futures sembollerindeki acik pozisyon miktarlarini {symbol: sum(abs(amt))} olarak doner (Hedge satirlarini ezmez)."""
        if not (self.live_trading and self.is_configured()):
            return None
        resp = self._request("GET", "/fapi/v2/positionRisk", signed=True)
        if not isinstance(resp, list):
            return None
        totals: Dict[str, float] = {}
        for pos in resp:
            sym = pos.get("symbol")
            if sym:
                totals[str(sym)] = totals.get(str(sym), 0.0) + abs(float(pos.get("positionAmt", 0.0) or 0.0))
        return totals

    def get_recent_exit_summary(
        self, binance_symbol: str, exit_side: str, min_time_ms: int
    ) -> Optional[Dict[str, Any]]:
        """Belirli bir acilis zamanindan sonraki gerceklesen cikis emirlerini (FILLED) ozetler."""
        if not (self.live_trading and self.is_configured()):
            return None
        orders = self._request(
            "GET",
            "/fapi/v1/allOrders",
            params={"symbol": binance_symbol, "limit": 50},
            signed=True,
        )
        if not isinstance(orders, list):
            return None

        exit_orders: List[Dict[str, Any]] = []
        entry_orders: List[Dict[str, Any]] = []
        for o in orders:
            if o.get("status") not in ("FILLED", "PARTIALLY_FILLED"):
                continue
            ts = int(o.get("updateTime") or o.get("time") or 0)
            qty = float(o.get("executedQty", 0.0) or 0.0)
            if ts < min_time_ms or qty <= 0:
                continue
            if o.get("side") == exit_side:
                exit_orders.append(o)
            else:
                entry_orders.append(o)

        if not exit_orders:
            # Tetiklenen SL/TP algo emirleri veya allOrders disinda kalan dolumlar icin userTrades + allAlgoOrders fallback
            utrades_fb = self._request(
                "GET", "/fapi/v1/userTrades", params={"symbol": binance_symbol, "limit": 100}, signed=True
            )
            fb_exits: List[Dict[str, Any]] = []
            if isinstance(utrades_fb, list):
                close_trades = [
                    u for u in utrades_fb
                    if str(u.get("side", "")).upper() == exit_side.upper()
                    and int(u.get("time") or 0) >= min_time_ms
                    and float(u.get("qty") or 0.0) > 0
                ]
                if close_trades:
                    tot_q = sum(float(u.get("qty") or 0.0) for u in close_trades)
                    tot_n = sum(float(u.get("qty") or 0.0) * float(u.get("price") or 0.0) for u in close_trades)
                    avg_p = (tot_n / tot_q) if tot_q > 0 else 0.0
                    rp = sum(float(u.get("realizedPnl") or 0.0) for u in close_trades)
                    cm = sum(float(u.get("commission") or 0.0) for u in close_trades if u.get("commissionAsset") == "USDT")
                    fb_order = {
                        "orderId": close_trades[-1].get("orderId"),
                        "executedQty": str(tot_q),
                        "avgPrice": str(avg_p),
                        "updateTime": int(close_trades[-1].get("time") or 0),
                        "origType": "USER_TRADE",
                        "source": "userTrades_fallback",
                    }
                    return {
                        "exit_orders": [fb_order],
                        "total_qty": tot_q,
                        "weighted_avg_price": avg_p,
                        "latest_avg_price": avg_p,
                        "latest_time_ms": fb_order["updateTime"],
                        "entry_avg_price": 0.0,
                        "realized_net_usd": round(rp - cm, 4),
                        "tp1_order": None,
                        "tp2_order": None,
                        "final_order": fb_order,
                    }
            return {
                "exit_orders": [],
                "total_qty": 0.0,
                "weighted_avg_price": 0.0,
                "latest_avg_price": 0.0,
                "latest_time_ms": 0,
                "entry_avg_price": 0.0,
                "realized_net_usd": None,
                "tp1_order": None,
                "tp2_order": None,
                "final_order": None,
            }

        exit_orders.sort(key=lambda o: int(o.get("updateTime") or o.get("time") or 0))
        total_qty = 0.0
        weighted_notional = 0.0
        tp1_order = None
        tp2_order = None
        for o in exit_orders:
            qty = float(o.get("executedQty", 0.0) or 0.0)
            px = float(o.get("avgPrice", 0.0) or o.get("price", 0.0) or 0.0)
            total_qty += qty
            weighted_notional += qty * px
            cid = str(o.get("clientOrderId", ""))
            if "_TP2" in cid:
                tp2_order = o
            elif "_TP1" in cid or (o.get("type") == "LIMIT" and o.get("reduceOnly")):
                tp1_order = o

        entry_avg_price = 0.0
        if entry_orders:
            entry_orders.sort(key=lambda o: int(o.get("time") or o.get("updateTime") or 0))
            eq = sum(float(o.get("executedQty", 0.0) or 0.0) for o in entry_orders)
            en = sum(
                float(o.get("executedQty", 0.0) or 0.0) * float(o.get("avgPrice", 0.0) or o.get("price", 0.0) or 0.0)
                for o in entry_orders
            )
            if eq > 0:
                entry_avg_price = en / eq

        final_order = exit_orders[-1]
        latest_avg_price = float(
            final_order.get("avgPrice", 0.0) or final_order.get("price", 0.0) or 0.0
        )
        latest_time_ms = int(
            final_order.get("updateTime") or final_order.get("time") or 0
        )

        # Borsadan gerceklesen net USDT kar/zarar (realizedPnl - komisyon) hesapla
        realized_net_usd: Optional[float] = None
        trade_order_ids = {o.get("orderId") for o in (entry_orders + exit_orders) if o.get("orderId")}
        if trade_order_ids:
            utrades = self._request(
                "GET", "/fapi/v1/userTrades", params={"symbol": binance_symbol, "limit": 100}, signed=True
            )
            if isinstance(utrades, list):
                matched = [u for u in utrades if u.get("orderId") in trade_order_ids]
                if matched:
                    rp = sum(float(u.get("realizedPnl", 0.0) or 0.0) for u in matched)
                    cm = sum(
                        float(u.get("commission", 0.0) or 0.0)
                        for u in matched
                        if u.get("commissionAsset") == "USDT"
                    )
                    realized_net_usd = round(rp - cm, 4)

        return {
            "exit_orders": exit_orders,
            "total_qty": total_qty,
            "weighted_avg_price": (weighted_notional / total_qty) if total_qty > 0 else 0.0,
            "latest_avg_price": latest_avg_price,
            "latest_time_ms": latest_time_ms,
            "entry_avg_price": entry_avg_price,
            "realized_net_usd": realized_net_usd,
            "tp1_order": tp1_order,
            "tp2_order": tp2_order,
            "final_order": final_order,
        }

    def get_futures_market_price(
        self, binance_symbol: str, side: str
    ) -> Optional[float]:
        """Belirtilen sembolde anlik Futures emir defteri fiyatini (BUY->ask, SELL->bid) doner."""
        book = self._request(
            "GET", "/fapi/v1/ticker/bookTicker", params={"symbol": binance_symbol}, signed=False
        )
        if isinstance(book, dict):
            key = "askPrice" if side.upper() == "BUY" else "bidPrice"
            px = float(book.get(key) or 0.0)
            if px > 0:
                return px
        last = self._request(
            "GET", "/fapi/v1/ticker/price", params={"symbol": binance_symbol}, signed=False
        )
        if isinstance(last, dict):
            px = float(last.get("price") or 0.0)
            if px > 0:
                return px
        return None

    def get_futures_candle_extremes(
        self, binance_symbol: str, bar_time_ms: int
    ) -> Optional[Tuple[float, float]]:
        """Belirtilen UTC 1m barı için gerçek Binance Futures (high, low) değerlerini döner."""
        klines = self._request(
            "GET",
            "/fapi/v1/klines",
            params={"symbol": binance_symbol, "interval": "1m", "startTime": bar_time_ms, "limit": 1},
            signed=False,
        )
        if isinstance(klines, list) and klines:
            k = klines[0]
            if isinstance(k, list) and len(k) >= 4 and int(k[0]) == bar_time_ms:
                return float(k[2]), float(k[3])
        return None

    def get_open_position_amt(self, binance_symbol: str) -> Optional[float]:
        """Borsada ilgili sembolde halen açık olan toplam pozisyon büyüklüğünü döner (yoksa 0.0, API hatasında None)."""
        if not (self.live_trading and self.is_configured()):
            return None
        resp = self._request("GET", "/fapi/v2/positionRisk", params={"symbol": binance_symbol}, signed=True)
        if isinstance(resp, list):
            total = 0.0
            for pos in resp:
                if pos.get("symbol") == binance_symbol:
                    total += abs(float(pos.get("positionAmt", 0.0) or 0.0))
            return total
        return None

    @staticmethod
    def _is_algo_ok(resp: Any) -> bool:
        return isinstance(resp, dict) and "algoId" in resp and "error" not in resp

    def _get_mark_price(self, binance_symbol: str) -> Optional[float]:
        resp = self._request("GET", "/fapi/v1/premiumIndex", params={"symbol": binance_symbol}, signed=False)
        if isinstance(resp, dict):
            try:
                px = float(resp.get("markPrice") or 0.0)
                if px > 0:
                    return px
            except (TypeError, ValueError):
                pass
        return None

    def _get_open_algo_orders(self, binance_symbol: str) -> Optional[List[Dict[str, Any]]]:
        resp = self._request("GET", "/fapi/v1/openAlgoOrders", params={"symbol": binance_symbol}, signed=True)
        if isinstance(resp, list):
            return resp
        if isinstance(resp, dict) and isinstance(resp.get("orders"), list):
            return resp["orders"]
        return None

    def has_active_stop_loss(self, binance_symbol: str) -> Optional[bool]:
        """Açık bir STOP/STOP_MARKET algo emri olup olmadığını döner (API hatasında None)."""
        if not (self.live_trading and self.is_configured()):
            return None
        algos = self._get_open_algo_orders(binance_symbol)
        if algos is None:
            return None
        for a in algos:
            otype = str(a.get("orderType") or a.get("type") or "").upper()
            if "STOP" in otype:
                return True
        return False

    def is_external_trawma_position(self, binance_symbol: str) -> bool:
        """Borsadaki açık pozisyonun kardeş Trawma botu (TRAWMA_*) tarafından açılıp açılmadığını denetler."""
        if not (self.live_trading and self.is_configured()):
            return False
        resp = self._request("GET", "/fapi/v1/allOrders", params={"symbol": binance_symbol, "limit": 15}, signed=True)
        if not isinstance(resp, list):
            return False
        latest_trawma_ts = -1
        latest_begonya_ts = -1
        for o in resp:
            if float(o.get("executedQty") or 0.0) <= 0.0:
                continue
            cid = str(o.get("clientOrderId") or "")
            ts = int(o.get("updateTime") or o.get("time") or 0)
            if cid.startswith("TRAWMA_"):
                latest_trawma_ts = max(latest_trawma_ts, ts)
            elif cid.startswith("BIN_") or cid.startswith("BEG"):
                latest_begonya_ts = max(latest_begonya_ts, ts)
        return latest_trawma_ts > 0 and latest_trawma_ts > latest_begonya_ts

    def _place_stop_loss_algo(
        self, binance_symbol: str, exit_side: str, trigger_price: float, client_algo_id: Optional[str] = None
    ) -> Dict[str, Any]:
        cid = client_algo_id or f"B_SL_{binance_symbol[:10]}_{int(time.time())}_{uuid.uuid4().hex[:4]}"
        if len(cid) > 36:
            cid = cid[:36]
        sl_params = {
            "algoType": "CONDITIONAL",
            "symbol": binance_symbol,
            "side": exit_side,
            "type": "STOP_MARKET",
            "triggerPrice": self._api_price(binance_symbol, trigger_price),
            "closePosition": "true",
            "workingType": "MARK_PRICE",
            "clientAlgoId": cid,
        }
        return self._request("POST", "/fapi/v1/algoOrder", params=sl_params, signed=True)

    def _cancel_order_by_id(self, binance_symbol: str, order_id: Any) -> bool:
        if not order_id or not (self.live_trading and self.is_configured()):
            return False
        resp = self._request("DELETE", "/fapi/v1/order", params={"symbol": binance_symbol, "orderId": order_id}, signed=True)
        return isinstance(resp, dict) and "error" not in resp

    def _cancel_algo_order(self, binance_symbol: str, algo_id: Any) -> bool:
        if not algo_id or not (self.live_trading and self.is_configured()):
            return False
        resp = self._request("DELETE", "/fapi/v1/algoOrder", params={"symbol": binance_symbol, "algoId": algo_id}, signed=True)
        return isinstance(resp, dict) and "error" not in resp

    def _emergency_flatten(self, binance_symbol: str, exit_side: str, reason_tag: str, details: str) -> bool:
        """SL korunamadığında canlı pozisyonu kapatır ve yalnız sıfırlandığı teyit edildiğinde emirleri silip başarı bildirir."""
        try:
            pos_amt = self.get_open_position_amt(binance_symbol)
            if pos_amt is None:
                logger.critical(
                    f"🚨 [ACİL KAPATMA DOĞRULANAMADI - {reason_tag}] {binance_symbol} pozisyonu okunamadı; koruyucu emirlere dokunulmadı."
                )
                self._notify(
                    f"🚨 ACİL KAPATMA TEYİTSİZ ({binance_symbol})",
                    f"• Kod: <code>{reason_tag}</code>\n• Durum: Pozisyon sorgusu başarısız, açık emirler korundu.\n• Sebep: <code>{details}</code>",
                )
                return False

            if pos_amt > 1e-8:
                close_cid = f"B_EMG_{binance_symbol[:10]}_{int(time.time())}_{uuid.uuid4().hex[:4]}"
                if len(close_cid) > 36:
                    close_cid = close_cid[:36]
                close_resp = self._request(
                    "POST",
                    "/fapi/v1/order",
                    params={
                        "symbol": binance_symbol,
                        "side": exit_side,
                        "type": "MARKET",
                        "quantity": self._api_qty(binance_symbol, pos_amt),
                        "reduceOnly": "true",
                        "newClientOrderId": close_cid,
                    },
                    signed=True,
                )
                logger.critical(f"🚨 [ACİL KAPATMA - {reason_tag}] {binance_symbol} qty={pos_amt}: {close_resp}")
                if not isinstance(close_resp, dict) or "orderId" not in close_resp:
                    self._notify(
                        f"🚨 ACİL KAPATMA REDDEDİLDİ ({binance_symbol})",
                        f"• Kod: <code>{reason_tag}</code>\n• Yanıt: <code>{close_resp}</code>\n• Mevcut SL/emirler silinmedi.",
                    )
                    return False

                remaining = self.get_open_position_amt(binance_symbol)
                if remaining is None or remaining > 1e-8:
                    self._notify(
                        f"🚨 ACİL KAPATMA EKSİK KALDI ({binance_symbol})",
                        f"• Kod: <code>{reason_tag}</code>\n• Kalan Miktar: <code>{remaining}</code>\n• Açık emirler korundu.",
                    )
                    return False

            self.cancel_open_orders(binance_symbol)
            self._notify(
                f"🚨 ACİL POZİSYON KAPATILDI ({binance_symbol})",
                f"• Kod: <code>{reason_tag}</code>\n• Sebep: <code>{details}</code>",
            )
            return True
        except Exception as exc:
            logger.critical(f"🚨 [ACİL KAPATMA HATASI] {binance_symbol}: {exc}")
            return False

    def _replace_stop_loss_safe(
        self, binance_symbol: str, exit_side: str, new_sl_price: float, fallback_sl_price: Optional[float] = None
    ) -> bool:
        """Önce yeni SL yerleştirilir (kesintisiz); yalnız -4130 çakışması varsa niyet kaydedilip eski silinir."""
        existing = self._get_open_algo_orders(binance_symbol) or []
        prev_triggers: List[float] = []
        prev_ids: List[Any] = []
        for a in existing:
            otype = str(a.get("orderType") or a.get("type") or "").upper()
            if "STOP" in otype:
                if a.get("algoId"):
                    prev_ids.append(a.get("algoId"))
                try:
                    tp = float(a.get("triggerPrice") or 0.0)
                    if tp > 0:
                        prev_triggers.append(tp)
                except (TypeError, ValueError):
                    pass

        mark_px = self._get_mark_price(binance_symbol)
        if mark_px is not None:
            would_trigger = (mark_px <= new_sl_price) if exit_side == "SELL" else (mark_px >= new_sl_price)
            if would_trigger and prev_triggers:
                logger.warning(
                    f"⚠️ [SL GÜNCELLEME ERTELENDİ] {binance_symbol} anlık mark ({mark_px}) yeni SL ({new_sl_price}) "
                    f"sınırını geçmiş; mevcut SL ({prev_triggers[-1]}) korunuyor."
                )
                return False

        # 1. ÖNCE YENİ SL GÖNDER (Eski SL henüz silinmedi -> sıfır korumasız pencere!)
        sl_resp = self._place_stop_loss_algo(binance_symbol, exit_side, new_sl_price)
        if self._is_algo_ok(sl_resp):
            new_id = sl_resp.get("algoId")
            for old_id in prev_ids:
                if old_id and old_id != new_id:
                    self._cancel_algo_order(binance_symbol, old_id)
            return True

        raw_code = sl_resp.get("raw", {}).get("code") if isinstance(sl_resp, dict) else None
        if raw_code != -4130:
            # Eski SL hala canlı olduğu için silmeden güvenle geri dön
            logger.error(f"❌ [YENİ SL BAŞARISIZ - ESKİ SL HİÇ SİLİNMEDİ] {binance_symbol} -> {new_sl_price}: {sl_resp}")
            return False

        # 2. Yalnız Binance -4130 (aynı yönde açık closePosition=true çakışması) dönerse kalıcı niyet kaydedip değiştir
        self._replace_intents[binance_symbol] = {
            "target_sl": new_sl_price,
            "fallback_sl": prev_triggers[-1] if prev_triggers else fallback_sl_price,
            "prev_ids": prev_ids,
        }
        if prev_ids:
            for old_id in prev_ids:
                self._cancel_algo_order(binance_symbol, old_id)
        else:
            self.cancel_open_orders(binance_symbol, order_type="STOP_MARKET")

        sl_resp = self._place_stop_loss_algo(binance_symbol, exit_side, new_sl_price)
        if not self._is_algo_ok(sl_resp):
            time.sleep(0.25)
            sl_resp = self._place_stop_loss_algo(binance_symbol, exit_side, new_sl_price)
        if self._is_algo_ok(sl_resp):
            self._replace_intents.pop(binance_symbol, None)
            return True

        logger.error(f"❌ [YENİ SL BAŞARISIZ (-4130 SONRASI)] {binance_symbol} -> {new_sl_price}: {sl_resp}")
        restore_px = prev_triggers[-1] if prev_triggers else fallback_sl_price
        if restore_px and restore_px > 0:
            restore_resp = self._place_stop_loss_algo(binance_symbol, exit_side, restore_px)
            if self._is_algo_ok(restore_resp):
                self._replace_intents.pop(binance_symbol, None)
                logger.warning(f"🛡️ {binance_symbol} eski SL ({restore_px}) güvenli biçimde geri yüklendi.")
                self._notify(
                    f"⚠️ SL GÜNCELLENEMEDİ - ESKİ SL KORUNDU ({binance_symbol})",
                    f"• Hedef Yeni SL: <code>{new_sl_price}</code>\n• Korunan SL: <code>{restore_px}</code>\n• Yanıt: <code>{sl_resp}</code>",
                )
                return False

        self._emergency_flatten(
            binance_symbol, exit_side, "SL_REPLACE_FAILED",
            f"Yeni SL ({new_sl_price}) ve yedek SL geri yüklemesi başarısız oldu: {sl_resp}",
        )
        return False

    def compute_tp2_split(
        self,
        binance_symbol: str,
        rem_pos: float,
        initial_qty: float,
        scaled_tp2_price: float,
    ) -> Dict[str, Any]:
        """TP2 (%30 kâr + %20 Runner) bölünmesinin Binance min_qty ve min_notional şartlarını sağlar mı?"""
        filt = self.symbol_filters.get(binance_symbol, {})
        min_qty = float(filt.get("min_qty", 0.001) or 0.001)
        min_notional = float(filt.get("min_notional", 5.0) or 5.0)

        base_initial = float(initial_qty or 0.0)
        if base_initial <= 0.0:
            base_initial = rem_pos * 2.0

        raw_tp2 = min(rem_pos, base_initial * TP2_CLOSE_RATIO)
        tp2_qty = self.format_quantity(binance_symbol, raw_tp2)
        runner_qty = self.format_quantity(binance_symbol, max(0.0, rem_pos - tp2_qty))

        tp2_qty_ok = tp2_qty >= min_qty
        runner_qty_ok = runner_qty >= min_qty
        tp2_notional_ok = (scaled_tp2_price <= 0.0) or (tp2_qty * scaled_tp2_price >= min_notional)
        runner_notional_ok = (scaled_tp2_price <= 0.0) or (runner_qty * scaled_tp2_price >= min_notional)

        if tp2_qty_ok and runner_qty_ok and tp2_notional_ok and runner_notional_ok:
            return {
                "can_split": True,
                "tp2_qty": tp2_qty,
                "runner_qty": runner_qty,
                "reason": "OK",
            }
        return {
            "can_split": False,
            "tp2_qty": 0.0,
            "runner_qty": rem_pos,
            "reason": (
                f"BELOW_MIN_LOT_OR_NOTIONAL(tp2={tp2_qty},runner={runner_qty},"
                f"min_qty={min_qty},min_notional={min_notional})"
            ),
        }

    def _submit_tp2_limit_order(
        self,
        trade: Dict[str, Any],
        binance_symbol: str,
        price_scale: float,
        exit_side: str,
        rem_pos: float,
        retry_once: bool = True,
    ) -> Tuple[bool, bool]:
        """
        TP2 (%30 likidite havuzu hedefi) reduceOnly LIMIT emrini kurar.
        Returns: (ok_or_skipped, limit_placed)
        """
        tp2 = float(trade.get("tp2") or 0.0)
        if tp2 <= 0.0 or rem_pos <= 1e-8:
            trade["tp2_update_pending"] = False
            return True, False

        scaled_tp2 = self.format_price(binance_symbol, tp2 * price_scale)
        filt = self.symbol_filters.get(binance_symbol, {})
        min_qty = float(filt.get("min_qty", 0.001) or 0.001)

        if trade.get("trailing_mode") == "POST_TP2_RUNNER":
            initial_qty = float(
                trade.get("initial_quantity")
                or trade.get("planned_quantity")
                or trade.get("quantity")
                or (rem_pos * 2.0)
            )
            split = self.compute_tp2_split(binance_symbol, rem_pos, initial_qty, scaled_tp2)
            if not split["can_split"]:
                trade["tp2_partial_mode"] = False
                trade["tp2_planned_qty"] = 0.0
                trade["runner_planned_qty"] = rem_pos
                trade["tp2_update_pending"] = False
                logger.info(
                    f"ℹ️ {binance_symbol} %30 TP2 / %20 Runner bölünmesi min lot/notional altında ({split['reason']}); "
                    f"TP2 limit emri atlandı ve kalan pozisyon Runner bırakıldı."
                )
                return True, False
            target_qty = split["tp2_qty"]
            trade["tp2_partial_mode"] = True
            trade["tp2_planned_qty"] = split["tp2_qty"]
            trade["runner_planned_qty"] = split["runner_qty"]
        else:
            target_qty = self.format_quantity(binance_symbol, rem_pos)
            if target_qty < min_qty:
                trade["tp2_update_pending"] = False
                return True, False

        tp2_cid = f"{trade.get('id', 'BEG')[:16]}_TP2_{uuid.uuid4().hex[:6]}"
        if len(tp2_cid) > 36:
            tp2_cid = tp2_cid[:36]
        tp2_params = {
            "symbol": binance_symbol,
            "side": exit_side,
            "type": "LIMIT",
            "price": self._api_price(binance_symbol, scaled_tp2),
            "quantity": self._api_qty(binance_symbol, target_qty),
            "reduceOnly": "true",
            "timeInForce": "GTC",
            "newClientOrderId": tp2_cid,
        }
        tp2_resp = self._request("POST", "/fapi/v1/order", params=tp2_params, signed=True)
        if retry_once and (not isinstance(tp2_resp, dict) or "orderId" not in tp2_resp):
            time.sleep(0.2)
            tp2_resp = self._request("POST", "/fapi/v1/order", params=tp2_params, signed=True)
        placed = isinstance(tp2_resp, dict) and ("orderId" in tp2_resp)
        trade["tp2_update_pending"] = not placed
        if not placed:
            logger.warning(f"⚠️ TP2 limit emri yerleştirilemedi ({binance_symbol}): {tp2_resp}")
        return placed, placed

    def ensure_take_profit_orders(self, trade: Dict[str, Any], pos_amt: float, stage: Optional[str] = None) -> bool:
        """TP1 (%50) veya TP2 (%30 havuz hedefi) limit emirlerinin borsada kurulu olduğunu doğrular / yeniden dener."""
        symbol = trade.get("symbol")
        mapping = self.map_symbol(symbol)
        if not mapping or not (self.live_trading and self.is_configured()):
            return True
        if pos_amt <= 1e-8:
            return True
        binance_symbol, price_scale = mapping
        exit_side = "SELL" if trade.get("direction", "").upper() == "LONG" else "BUY"
        min_qty = self.symbol_filters.get(binance_symbol, {}).get("min_qty", 0.001)

        status = trade.get("status", "OPEN")
        target_stage = stage or ("TP2" if status in ("TP1_HIT", "TRAILING_ACTIVE") else "TP1")
        if target_stage == "TP2" and (
            trade.get("tp2_partial_mode") is False
            or trade.get("tp2_partial_hit")
            or (status == "TRAILING_ACTIVE" and trade.get("trailing_mode") == "POST_TP2_RUNNER")
        ):
            trade["tp2_update_pending"] = False
            return True

        open_orders = self._request("GET", "/fapi/v1/openOrders", params={"symbol": binance_symbol}, signed=True)
        if not isinstance(open_orders, list):
            return False
        has_tp_limit = any(
            o.get("side") == exit_side and o.get("type") == "LIMIT" and bool(o.get("reduceOnly", True))
            for o in open_orders
        )
        if has_tp_limit:
            if target_stage == "TP1":
                trade["tp1_update_pending"] = False
                trade["tp1_placed"] = True
            else:
                trade["tp2_update_pending"] = False
            return True

        if target_stage == "TP1":
            tp_price = float(trade.get("tp1") or 0.0)
            if tp_price <= 0:
                return True
            planned = float(trade.get("planned_quantity") or trade.get("quantity") or pos_amt)
            target_qty = self.format_quantity(binance_symbol, min(pos_amt, planned / 2.0))
            if target_qty < min_qty:
                return True
            cid = f"{trade.get('id', 'BEG')[:20]}_TP1"
            if len(cid) > 36:
                cid = cid[:36]
            scaled_tp = self.format_price(binance_symbol, tp_price * price_scale)
            tp_params = {
                "symbol": binance_symbol,
                "side": exit_side,
                "type": "LIMIT",
                "price": self._api_price(binance_symbol, scaled_tp),
                "quantity": self._api_qty(binance_symbol, target_qty),
                "reduceOnly": "true",
                "timeInForce": "GTC",
                "newClientOrderId": cid,
            }
            resp = self._request("POST", "/fapi/v1/order", params=tp_params, signed=True)
            if isinstance(resp, dict) and "orderId" in resp:
                trade["tp1_update_pending"] = False
                trade["tp1_placed"] = True
                return True
            logger.warning(f"⚠️ {target_stage} emri yeniden yerleştirilemedi ({binance_symbol}): {resp}")
            return False

        ok_or_skipped, _ = self._submit_tp2_limit_order(
            trade, binance_symbol, price_scale, exit_side, pos_amt, retry_once=False
        )
        return ok_or_skipped

    def ensure_limit_fill_protection(self, trade: Dict[str, Any], pos_amt: float) -> bool:
        """Limit giriş dolduğunda açık SL ve TP1 limitini doğrular/kurar."""
        symbol = trade.get("symbol")
        mapping = self.map_symbol(symbol)
        if not mapping or not (self.live_trading and self.is_configured()):
            return True
        binance_symbol, _ = mapping
        has_sl = self.has_active_stop_loss(binance_symbol)
        if has_sl is False:
            self.restore_stop_loss(trade)
        return self.ensure_take_profit_orders(trade, pos_amt, stage="TP1")

    def restore_stop_loss(self, trade: Dict[str, Any]) -> bool:
        """Açık pozisyonda SL algo emri kaybolmuşsa trade current_sl ile yeniden yerleştirir; mark geçmişse kapatır."""
        symbol = trade.get("symbol")
        mapping = self.map_symbol(symbol)
        if not mapping or not (self.live_trading and self.is_configured()):
            return True
        binance_symbol, price_scale = mapping
        exit_side = "SELL" if trade.get("direction", "").upper() == "LONG" else "BUY"
        cur_sl = float(trade.get("current_sl") or trade.get("original_sl") or 0.0)
        if cur_sl <= 0:
            return False
        scaled_sl = self.format_price(binance_symbol, cur_sl * price_scale)
        resp = self._place_stop_loss_algo(binance_symbol, exit_side, scaled_sl)
        if self._is_algo_ok(resp):
            logger.warning(f"🛡️ [SL GERİ YÜKLENDİ] {binance_symbol} pozisyonunda eksik olan SL yeniden konuldu -> {scaled_sl}")
            return True
        self._emergency_flatten(
            binance_symbol, exit_side, "MISSING_SL_UNRESTORABLE",
            f"Açık pozisyonda SL kayıp ve {scaled_sl} yeniden konulamadı: {resp}",
        )
        return False

    def sync_outcome_event(
        self,
        event_type: str,
        trade: Dict[str, Any],
        details: Optional[Dict[str, Any]] = None,
    ) -> bool:
        """
        KULLANICI KORUMA KURALI 3:
        Gölge işlemlerdeki mantığın BİREBİR AYNISINI borsa üzerinde uygular:
        - EVENT_TP1_HIT: İlk TP (1.0R) vurulduğunda %50 kâr alınmıştır. Borsa tarafındaki Stop-Loss
                         Break-Even'a çekilir ve 15m likidite havuzu (TP2) için %30 Limit emir konur (kalan %20 Runner).
        - EVENT_TRAILING_SL: TP2 (Likidite Havuzu) alındıktan sonra devreye giren Hibrit Trailing SL borsa SL'sine işlenir.
        - EVENT_CLOSED: Pozisyon kapandığında borsa üzerindeki tüm açık limit ve stop emirleri otomatik iptal edilir.
        """
        symbol = trade.get("symbol")
        mapping = self.map_symbol(symbol)
        if not mapping:
            return False

        binance_symbol, price_scale = mapping
        direction = trade.get("direction", "").upper()
        exit_side = "SELL" if direction == "LONG" else "BUY"

        # Simülasyon modundaysa veya işlem borsada hiç açılmadıysa canlı emir gönderme
        if trade.get("binance_executed") is False:
            logger.info(f"ℹ️ [BINANCE SYNC ATLANDI] {binance_symbol} borsada açılmamış gölge işlem ({event_type}).")
            return False

        if not (self.live_trading and self.is_configured()):
            logger.info(f"🟡 [BINANCE DRY-RUN SYNC] {event_type} senkronize edildi ({binance_symbol})")
            return True

        try:
            # 1. TP1 VURULDU -> STOPU DERHAL BREAK-EVEN'A ÇEK VE TP2 (%30 HAVUZ) LİMİTİ KUR
            if event_type == "EVENT_TP1_HIT":
                pos_amt = self.get_open_position_amt(binance_symbol)
                if pos_amt is None or pos_amt <= 0.0:
                    logger.info(f"ℹ️ [BINANCE SYNC] {binance_symbol} pozisyonu borsada açık değil veya okunamadı, BE/TP2 emri atlandı.")
                    return False

                qty_expected = float(trade.get("quantity") or 0.0)
                if qty_expected > 0 and pos_amt > qty_expected * 0.70 and trade.get("tp1_source") != "BINANCE_RECONCILE":
                    logger.warning(
                        f"⏸️ [BINANCE SYNC BEKLİYOR] {binance_symbol} TP1 henüz borsada gerçekleşmedi "
                        f"(açık={pos_amt}, ilk={qty_expected}); orijinal SL korunuyor, BE/TP2 erteleniyor."
                    )
                    return False

                logger.info(f"🎯 [BINANCE SYNC] TP1 Alındı ({binance_symbol})! Stop seviyesi Break-Even'a çekiliyor...")
                entry_price = self.format_price(binance_symbol, float(trade["entry"]) * price_scale)
                orig_sl_scaled = self.format_price(binance_symbol, float(trade.get("original_sl", trade["entry"])) * price_scale)

                sl_ok = self._replace_stop_loss_safe(
                    binance_symbol, exit_side, entry_price, fallback_sl_price=orig_sl_scaled
                )

                # Eski TP1 limit emri kaldıysa iptal et ve TP2 (%30 havuz) limit emrini yerleştir
                self.cancel_open_orders(binance_symbol, order_type="LIMIT")
                tp2 = float(trade.get("tp2", 0.0))
                tp2_placed = True
                tp2_limit_placed = False
                if tp2 > 0:
                    rem_pos = self.get_open_position_amt(binance_symbol)
                    if rem_pos is None:
                        tp2_placed = False
                        trade["tp2_update_pending"] = True
                        logger.warning(f"⚠️ TP2 yerleştirilemedi ({binance_symbol}): kalan pozisyon miktarı okunamadı.")
                    elif rem_pos > 1e-8:
                        tp2_placed, tp2_limit_placed = self._submit_tp2_limit_order(
                            trade, binance_symbol, price_scale, exit_side, rem_pos, retry_once=True
                        )
                else:
                    trade["tp2_update_pending"] = False

                if sl_ok and self.notifier and self.notifier.is_configured():
                    if trade.get("tp2_partial_mode") is False:
                        tp2_note = (
                            f"Min lot/tutar nedeni ile %30 TP2 Limit konmadı; kalan tüm pozisyon "
                            f"TP2 havuzu ({trade.get('tp2')}) için Trailing Runner bırakıldı."
                        )
                    elif tp2_limit_placed:
                        tp2_note = (
                            f"TP2 Likidite Havuzu ({trade.get('tp2')}) için %30 Kâr Al Limit kondu; "
                            f"kalan %20 Trailing Runner koşacak."
                        )
                    elif not tp2_placed:
                        tp2_note = f"⚠️ TP2 ({trade.get('tp2')}) emri kurulamadı; sonraki döngüde yeniden denenecek."
                    else:
                        tp2_note = f"Kalan %50 Pozisyon TP2 ({trade.get('tp2')}) için koşuyor."
                    try:
                        self.notifier.send_binance_update(
                            f"🎯 TP1 ALINDI - STOP GİRİŞE ÇEKİLDİ",
                            f"• Sembol: <b>{binance_symbol}</b> ({direction})\n"
                            f"• %50 Kâr Alındı.\n"
                            f"• Yeni Stop: <b>{entry_price} (Break-Even - Risk Sıfırlandı)</b>\n"
                            f"• {tp2_note}"
                        )
                    except Exception:
                        pass
                return sl_ok

            # 2. TP2 (LİKİDİTE HAVUZU) SONRASI TRAILING STOP AKTİF -> BORSA SL'SİNİ GÜNCELLE
            elif event_type == "EVENT_TRAILING_SL":
                pos_amt = self.get_open_position_amt(binance_symbol)
                if pos_amt is None or pos_amt <= 0.0:
                    logger.info(f"ℹ️ [BINANCE SYNC] {binance_symbol} pozisyonu borsada açık değil, Trailing SL atlandı.")
                    return False

                new_sl = float(trade.get("current_sl", trade.get("entry")))
                new_sl_price = self.format_price(binance_symbol, new_sl * price_scale)
                entry_fallback = self.format_price(binance_symbol, float(trade.get("entry", new_sl)) * price_scale)
                logger.info(f"🌊 [BINANCE SYNC] Trailing Stop güncelleniyor: {binance_symbol} -> {new_sl_price}")

                return self._replace_stop_loss_safe(
                    binance_symbol, exit_side, new_sl_price, fallback_sl_price=entry_fallback
                )

            # 3. İŞLEM KAPANDI -> ÖNCE POZİSYONUN KAPANDIĞINI TEYİT ET, SONRA EMİRLERİ SİL
            elif event_type == "EVENT_CLOSED":
                pos_amt = self.get_open_position_amt(binance_symbol)
                if pos_amt is None:
                    logger.critical(
                        f"🚨 [KAPANIŞ TEYİTSİZ] {binance_symbol} pozisyonu okunamadı; mevcut koruyucu emirler silinmedi!"
                    )
                    return False

                if pos_amt > 1e-8:
                    logger.warning(
                        f"🚨 [GÜVENLİK SİBOBU] {binance_symbol} kapanış isteğinde borsada {pos_amt} kontrat açık! "
                        f"Piyasadan kapatılıp sıfırlanması doğrulanıyor..."
                    )
                    cls_cid = f"{trade.get('id', 'BEG')[:16]}_CLS_{uuid.uuid4().hex[:6]}"
                    if len(cls_cid) > 36:
                        cls_cid = cls_cid[:36]
                    close_resp = self._request(
                        "POST",
                        "/fapi/v1/order",
                        params={
                            "symbol": binance_symbol,
                            "side": exit_side,
                            "type": "MARKET",
                            "quantity": self._api_qty(binance_symbol, pos_amt),
                            "reduceOnly": "true",
                            "newClientOrderId": cls_cid,
                        },
                        signed=True,
                    )
                    if not isinstance(close_resp, dict) or "orderId" not in close_resp:
                        logger.critical(f"🚨 {binance_symbol} kapanış emri reddedildi ({close_resp}); koruma silinmedi!")
                        return False
                    after_amt = self.get_open_position_amt(binance_symbol)
                    if after_amt is None or after_amt > 1e-8:
                        logger.critical(f"🚨 {binance_symbol} kapatma sonrası pozisyon sıfırlanmadı (kalan={after_amt}); koruma silinmedi!")
                        return False

                logger.info(f"🧹 [BINANCE SYNC] {binance_symbol} pozisyonu sıfırlandı/kapalı doğrulandı. Artık emirler temizleniyor...")
                self.cancel_open_orders(binance_symbol)
                return True

        except Exception as e:
            logger.error(f"Binance yaşam döngüsü senkronizasyon hatası ({event_type}): {e}")
            return False
        return True

    def cancel_open_orders(self, binance_symbol: str, order_type: Optional[str] = None):
        """Belirtilen semboldeki standart limit veya Algo/Koşullu açık emirleri iptal eder."""
        if not (self.live_trading and self.is_configured()):
            return

        try:
            # 1. Standart Açık Emirleri İptal Et (Limit TP1/TP2 vb.)
            if order_type is None or order_type == "LIMIT":
                self._request("DELETE", "/fapi/v1/allOpenOrders", params={"symbol": binance_symbol}, signed=True)
            # 2. Algo / Koşullu Açık Emirleri İptal Et (Stop Market, BE vb.)
            if order_type is None or order_type == "STOP_MARKET":
                self._request("DELETE", "/fapi/v1/algoOpenOrders", params={"symbol": binance_symbol}, signed=True)
            logger.debug(f"{binance_symbol} için açık emirler iptal edildi (filtre: {order_type or 'ALL'}).")
        except Exception as e:
            logger.warning(f"Açık emir iptal uyarısı ({binance_symbol}): {e}")
