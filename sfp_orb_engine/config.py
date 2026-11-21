"""
🌺 Begonya 00 (Cift Sifir) - Yapilandirma Modulu
SFP + Hacim Anomalisi ve ORB Seans Motoru
"""

import os
from pathlib import Path
from typing import Optional
from datetime import datetime, timezone
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

# --- GENEL PROJE YOLLARI ---
DATA_DIR = BASE_DIR / "data"
EVIDENCE_DIR = BASE_DIR / "evidence"
TELEMETRY_DIR = BASE_DIR / "telemetry"
SHARED_DIR = BASE_DIR / "shared"
CONFIG_DIR = BASE_DIR / "config"
MACRO_GATE_FILE = SHARED_DIR / "macro_bias_gate.json"
# Scheduler refreshes every four hours during sessions; allow one hour for
# inference/retries. Expired decisions must never authorize new entries.
MACRO_GATE_MAX_AGE_SECONDS = 5 * 3600
EXECUTION_POLICY_VERSION = "passive-limit-v3"
SYMBOL_MAP_FILE = CONFIG_DIR / "symbol_map.json"

for d in [DATA_DIR, EVIDENCE_DIR, TELEMETRY_DIR]:
    d.mkdir(parents=True, exist_ok=True)

# --- TWELVE DATA API AYARLARI ---
TWELVE_DATA_KEYS = [
    k for k in [
        os.getenv("TWELVE_DATA_API_KEY"),
        os.getenv("TWELVE_DATA_API_KEY_2"),
        os.getenv("TWELVE_DATA_API_KEY_3"),
    ] if k and k.strip()
]

# --- TELEGRAM AYARLARI ---
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")
REQUIRE_TELEGRAM_READINESS = os.getenv("REQUIRE_TELEGRAM_READINESS", "false").lower() == "true"
# TP/SL/BE pozisyon guncellemeleri Telegram'a canli bildirim olarak iletilir
NOTIFY_TRADE_LIFECYCLE = True

def round_price(val: float) -> float:
    """Parite fiyat büyüklüğüne göre dinamik ondalık yuvarlama (Memecoin 8 hane, Majör 2 hane)."""
    abs_val = abs(val)
    if abs_val == 0:
        return 0.0
    if abs_val >= 100:
        return round(val, 2)
    elif abs_val >= 1:
        return round(val, 4)
    elif abs_val >= 0.01:
        return round(val, 5)
    elif abs_val >= 0.0001:
        return round(val, 7)
    else:
        return round(val, 8)


# --- EVREN (SYMBOLS: BEGONYA VE SWING-BOS-CORE 60+ PARİTE TAM EVRENİ) ---
def load_all_universe_symbols() -> list:
    symbols = []
    if SYMBOL_MAP_FILE.exists():
        try:
            import json
            data = json.loads(SYMBOL_MAP_FILE.read_text(encoding="utf-8"))
            mappings = data.get("mappings", {})
            for k in mappings.keys():
                if k == "NAS100":
                    symbols.append("NAS100")
                elif k.startswith("USD") and len(k) == 6:
                    symbols.append(f"USD/{k[3:]}")
                elif k.endswith("USD"):
                    base = k[:-3]
                    symbols.append(f"{base}/USD")
                elif len(k) == 6:
                    symbols.append(f"{k[:3]}/{k[3:]}")
                else:
                    symbols.append(k)
        except Exception:
            pass

    for extra in ["QQQ", "SPY"]:
        if extra not in symbols:
            symbols.append(extra)

    return symbols if len(symbols) >= 10 else [
        "EUR/USD", "GBP/USD", "USD/JPY", "AUD/USD", "USD/CAD", "USD/CHF",
        "EUR/JPY", "GBP/JPY", "XAU/USD", "QQQ", "SPY", "BTC/USD", "ETH/USD", "SOL/USD"
    ]

ACTIVE_SYMBOLS = load_all_universe_symbols()

# --- ZAMAN DILIMLERI (TERCIH 2: BEGONYA ILE %100 SENKRON 15 DAKIKA) ---
PRIMARY_TIMEFRAME = "15m"       # Islem tetikleme zaman dilimi (Begonya ile tam eszamanli)
CONFIRMATION_TIMEFRAME = "1h"   # Trend & Yapi teyit dilimi
HIGHER_TIMEFRAME = "4h"         # HTF Rejim dilimi
ZERO_API_MODE = True            # Begonya'nin taranmis dosyalarindan diskten oku (0 API maliyeti)

# --- SFP (SWING FAILURE PATTERN) PARAMETRELERI ---
SFP_SWING_LOOKBACK = 15        # Swing High / Low tespit penceresi (bar sayisi)
SFP_MAX_SWEEP_BARS = 3         # Sweep'ten sonra kapanisin seviye icine donmesi icin maksimum bar
SFP_MIN_WICK_RATIO = 0.45      # Mumun fitil / toplam aralik orani (min red teyidi: %45 - Pin-bar / Hammer teyidi)
SFP_SL_BUFFER_ATR = 0.15       # Stop Loss'a eklenecek ATR carpan tamponu (varsayilan)
SFP_RR_TARGET_1 = 1.0          # TP1 Risk / Kazanc Orani (1.0R: %50 Kâr Al + BE)
SFP_RR_TARGET_2 = 3.0          # TP2 Yedek R:R (15m aktif likidite havuzu yoksa fallback)
SFP_MIN_RR_TARGET_1 = 1.0      # Zorunlu Minimum TP1 RR Eşiği
SFP_MIN_RR_TARGET_2 = 2.0      # Zorunlu Minimum TP2 RR Eşiği
SFP_MAX_RR_TARGET_2 = 5.0      # 15m Likidite Havuzu Maksimum TP2 RR Eşiği (CLT standardi)
TP1_CLOSE_RATIO = 0.50         # TP1 (1.0R) seviyesinde kapatilan pozisyon orani (%50)
TP2_CLOSE_RATIO = 0.30         # TP2 (15m Likidite Havuzu) kismi kar orani (%30 -> kalan %20 Runner)
TP2_RUNNER_RATIO = 0.20        # TP2 sonrasi Trailing Stop ile surulen Runner orani (%20)
TRAILING_LOCK_BUFFER_R = 0.75  # Havuz (TP2) sonrasi tepe-R (MFE) altindaki maksimum kar koruma tamponu
TRAILING_MIN_LOCK_R = 1.0      # Havuz (TP2) ulasildiginda kilitlenecek asgari R (+1.0R)
TRAILING_MIN_STEP_R = 0.20     # Canli Binance SL guncellemesi icin asgari R iyilesme adimi

# --- ENTRY & İCRAAT PARAMETRELERİ (MODEL A: %50 CE SNIPER + iFVG + BREAKER) ---
ENTRY_MODEL = os.getenv("ENTRY_MODEL", "CLOSE")  # "MIDPOINT" (%50 Consequent Encroachment) veya "CLOSE" (Market Kapanışı)
CRYPTO_MIN_SL_PCT = float(os.getenv("CRYPTO_MIN_SL_PCT", "0.0085"))  # Kripto CLOSE girislerde asgari %0.85 SL mesafesi (dar SL komisyon erimesini onler)
LIMIT_EXPIRY_BARS = int(os.getenv("LIMIT_EXPIRY_BARS", "32"))  # 15 dakikalık 16 bar = 4 saatlik limit emir geçerlilik süresi
REQUIRE_ENTRY_REACTION = False       # Slice-Through / Tepkisiz bölge delinmesi durumunda limiti iptal et
REQUIRE_PRO_TREND_AAA = False       # A+ ve AAA seviyesindeki kurumsal onaylı işlemlere izin ver (4H nötr dahil)
USE_IFVG_ENTRY = False               # Standart FVG yerine Inversion FVG (iFVG) %50 CE Limit girişi kullan
REQUIRE_STRUCTURAL_BREAKER = False   # Sweep öncesi son zıt yönlü Order Block (Breaker) gövde kırılımı zorunlu

# Conservative operational limits; these are not fitted to historical returns.
# Gunluk -3R / 3 ardisik stop kilidi kullanici talebiyle devre disi (env ile tekrar acilabilir).
ENABLE_DAILY_RISK_BRAKES = os.getenv("ENABLE_DAILY_RISK_BRAKES", "false").lower() == "true"
MAX_DAILY_LOSS_R = float(os.getenv("MAX_DAILY_LOSS_R", "3.0"))
MAX_CONSECUTIVE_STOPS = int(os.getenv("MAX_CONSECUTIVE_STOPS", "3"))
MAX_OPEN_RISK_R = 3.0
MAX_CURRENCY_RISK_R = 2.0

# Toksik / Aşırı Sahte İğne Üreten Parite Filtresi (SFP Taramasından Muaf)
EXCLUDED_SFP_SYMBOLS = ["GBP/JPY", "GBPJPY", "AUD/USD", "AUDUSD", "AUD/JPY", "AUDJPY", "CAD/JPY", "CADJPY"]

# --- BINANCE CANLI / TESTNET ICRAAT (LIVE EXECUTION) AYARLARI ---
BINANCE_API_KEY = os.getenv("BINANCE_API_KEY", "")
BINANCE_API_SECRET = os.getenv("BINANCE_API_SECRET", "")
BINANCE_TESTNET = os.getenv("BINANCE_TESTNET", "false").lower() == "true"
BINANCE_LIVE_TRADING = os.getenv("BINANCE_LIVE_TRADING", "false").lower() == "true"
BINANCE_MARKET_TYPE = "futures"  # SADECE USDT-M Vadeli Islemler (Diger cuzdan ve bakiyelere kesinlikle dokunulmaz)
BINANCE_AUTO_LEVERAGE = os.getenv("BINANCE_AUTO_LEVERAGE", "true").lower() == "true"
BINANCE_DEFAULT_LEVERAGE = int(os.getenv("BINANCE_DEFAULT_LEVERAGE", "5"))
BINANCE_MAX_LEVERAGE = int(os.getenv("BINANCE_MAX_LEVERAGE", "35"))
BINANCE_RISK_PER_TRADE_USD = float(os.getenv("BINANCE_RISK_PER_TRADE_USD", "5.0"))
BINANCE_MAX_RISK_USD = float(os.getenv("BINANCE_MAX_RISK_USD", "5.0"))  # Kesin SL tavanı: komisyon+kayma dahil asla $5 üzeri olmaz
BINANCE_RISK_PERCENT = float(os.getenv("BINANCE_RISK_PERCENT", "5.0"))  # Sabit %5 Risk (100$ bakiye icin 5$)
BINANCE_USE_PERCENT_RISK = os.getenv("BINANCE_USE_PERCENT_RISK", "true").lower() == "true"
# --- KRİPTO KORELASYON & SEPET RİSKİ KALKANI ---
# Altcoinlerin BTC ile yüksek korelasyonu nedeniyle aynı anda 5-6 coinin birden stop olmasını engeller
MAX_ACTIVE_CRYPTO_TRADES = int(os.getenv("MAX_ACTIVE_CRYPTO_TRADES", "3"))        # Stopu henüz BE'ye çekilmemiş maks. aktif riskli işlem
MAX_CRYPTO_SAME_DIRECTION = int(os.getenv("MAX_CRYPTO_SAME_DIRECTION", "3"))      # Aynı yönde (örn. 2 SHORT veya 2 LONG) maks. işlem
MAX_TOTAL_CRYPTO_TRADES = int(os.getenv("MAX_TOTAL_CRYPTO_TRADES", "5"))          # BE'dekiler dahil portföydeki mutlak azami kripto sayısı



# MODEL 2: İzin Verilen Likidite Havuzları (PDH/PDL + ASIAN_HIGH/ASIAN_LOW)
SFP_ALLOWED_POOLS = ["ASIAN_HIGH", "ASIAN_LOW", "PDH", "PDL", "SWING_HIGH", "SWING_LOW"]

# Enstrüman Bazlı Dinamik SL Tamponu (ATR Çarpanı)
# İkincil likidite iğnelerini ve mikro stop avlarını önlemek için
ASSET_SL_BUFFER_MAP = {
    # Emtialar ve Kripto (Derin likidite avı ve çift iğne toleransı)
    "XAU/USD": 0.35,
    "ETH/USD": 0.35,
    "BTC/USD": 0.35,
    "SOL/USD": 0.35,
    # Çaprazlar ve Endeksler
    "GBP/JPY": 0.25,
    "EUR/JPY": 0.25,
    "SPY": 0.22,
    "QQQ": 0.22,
    "NAS100": 0.22,
    # Forex Majörler (Dar ve hassas tampon)
    "EUR/USD": 0.15,
    "USD/CHF": 0.15,
    "GBP/USD": 0.18,
    "AUD/USD": 0.18,
    "USD/CAD": 0.18,
    "USD/JPY": 0.20,
    "NZD/USD": 0.18,
}
DEFAULT_SL_BUFFER_ATR = 0.20

CRYPTO_SYMBOLS = [
    "BTC", "ETH", "SOL", "LTC", "AVAX", "NEAR", "APT", "SEI", "ARB", "OP",
    "XRP", "ADA", "DASH", "BCH", "LINK", "DOT", "FET", "RENDER", "TAO",
    "VIRTUAL", "WLD", "ARKM", "IO", "UNI", "AAVE", "PENDLE", "INJ", "CHZ",
    "RVN", "GALA", "SAND", "DOGE", "PEPE", "SHIB", "WIF", "BONK", "FLOKI", "PENGU", "SUI"
]

CRYPTO_SYMBOL_SET = frozenset(CRYPTO_SYMBOLS)


def is_crypto(symbol: str) -> bool:
    if not symbol:
        return False
    upper = str(symbol).strip().upper()
    if "/" in upper or "-" in upper:
        token = upper.replace("-", "/").split("/", 1)[0]
    else:
        token = upper
        if token.endswith("USDT") and len(token) > 4:
            token = token[:-4]
        elif token.endswith("USD") and len(token) > 3 and token not in {"EURUSD", "GBPUSD", "AUDUSD", "NZDUSD", "XAUUSD"}:
            token = token[:-3]
    if token.startswith("1000") and len(token) > 4:
        token = token[4:]
    return token in CRYPTO_SYMBOL_SET

def is_session_active_for_scan(symbol: str, dt_utc: Optional[datetime] = None) -> bool:
    """
    Model 2 Seans Mimarisi (London Judas):
    - Hafta İçi (Pazartesi - Cuma): Yalnızca Forex ve Endeksler taranır, SADECE Londra Seansı (07:00 - 11:00 UTC).
      Kriptolar hafta içi taranmaz.
    - Hafta Sonu (Cumartesi / Pazar): Yalnızca Kripto Pariteleri taranır (07:00 - 11:00 UTC ve 13:00 - 17:00 UTC seans pencereleri).
      Forex ve hisse piyasaları hafta sonu taranmaz.
    """
    if dt_utc is None:
        dt_utc = datetime.now(timezone.utc)

    weekday = dt_utc.weekday()  # 0: Pzt ... 4: Cuma, 5: Cmt, 6: Pzr
    hour = dt_utc.hour
    crypto = is_crypto(symbol)

    # 1. Hafta Sonu (Cumartesi & Pazar)
    if weekday in [5, 6]:
        if not crypto:
            return False
        # Hafta sonu kripto seans saatleri: 07-11 UTC ve 13-17 UTC
        return (7 <= hour <= 11) or (13 <= hour <= 17)

    # 2. Hafta İçi (Pazartesi - Cuma)
    else:
        # Hem Forex/Emtia hem Kripto için yüksek hacimli seans pencereleri: Londra (07:00 - 11:00 UTC) ve New York (13:00 - 17:00 UTC)
        return (7 <= hour <= 11) or (13 <= hour <= 17)

def is_market_open(symbol: str, dt_utc: Optional[datetime] = None) -> bool:
    """
    Genel piyasa açık/kapalı kontrolü (Outcome Tracker açık pozisyon takibi için).
    Hafta sonu kapalı olan Forex, Emtia ve Hisse/Endeks piyasalarını filtreler.
    Kripto paralar 7/24 kesintisiz açıktır.
    """
    if is_crypto(symbol):
        return True  # Kripto 7/24 kesintisiz açık

    if dt_utc is None:
        dt_utc = datetime.now(timezone.utc)

    weekday = dt_utc.weekday()  # 0: Pazartesi ... 4: Cuma, 5: Cumartesi, 6: Pazar
    hour = dt_utc.hour

    # 1. Cumartesi: Tüm geleneksel piyasalar kapalı
    if weekday == 5:
        return False

    # 2. Cuma gecesi: FX & Emtia 21:00 UTC (TRT 00:00 Cumartesi) sonrasında kapanır
    if weekday == 4 and hour >= 21:
        return False

    # 3. Pazar: FX piyasası 21:00 UTC'ye (TRT Pazartesi 00:00) kadar kapalıdır
    if weekday == 6 and hour < 21:
        return False

    # 4. Hisse ve Endeksler (QQQ, SPY vb.) yalnızca ABD/AB nakit seansında aktiftir
    clean = symbol.replace("/", "").replace("-", "").upper()
    if clean in ["NAS100", "QQQ", "SPY", "SPX", "US30", "US100", "NDX"]:
        if weekday in [5, 6]:
            return False
        from zoneinfo import ZoneInfo
        dt_aware = dt_utc if dt_utc.tzinfo else dt_utc.replace(tzinfo=timezone.utc)
        ny_dt = dt_aware.astimezone(ZoneInfo("America/New_York"))
        ny_minutes = ny_dt.hour * 60 + ny_dt.minute
        return (9 * 60 + 30) <= ny_minutes < (16 * 60)

    if clean == "GER40":
        if weekday in [5, 6]:
            return False
        from zoneinfo import ZoneInfo
        dt_aware = dt_utc if dt_utc.tzinfo else dt_utc.replace(tzinfo=timezone.utc)
        de_dt = dt_aware.astimezone(ZoneInfo("Europe/Berlin"))
        de_minutes = de_dt.hour * 60 + de_dt.minute
        return (9 * 60) <= de_minutes < (17 * 60 + 30)

    return True

def get_asset_sl_buffer(symbol: str) -> float:
    # 1. Özel tanımlı listede varsa
    if symbol in ASSET_SL_BUFFER_MAP:
        return ASSET_SL_BUFFER_MAP[symbol]

    clean = symbol.replace("/", "").replace("-", "").upper()

    # 2. Altın & Değerli Metaller
    if any(m in clean for m in ["XAU", "GOLD", "SILVER", "XAG"]):
        return 0.35

    # 3. Kripto Paralar (Tüm Altcoinler)
    if is_crypto(symbol):
        return 0.35

    # 4. Endeksler
    if clean in ["NAS100", "QQQ", "SPY", "SPX", "US30", "GER40"]:
        return 0.22

    # 5. JPY Çaprazları
    if clean.endswith("JPY"):
        return 0.25

    # 6. FX Çaprazları
    if clean in ["EURGBP", "EURAUD", "AUDCAD", "CADCHF", "NZDCAD", "EURCHF", "GBPCHF", "AUDCHF", "NZDCHF", "CADJPY", "AUDJPY", "CHFJPY"]:
        return 0.20

    # 7. Forex Majörler
    if clean in ["EURUSD", "USDCHF"]:
        return 0.15
    if clean in ["GBPUSD", "AUDUSD", "USDCAD", "NZDUSD", "USDJPY"]:
        return 0.18

    return DEFAULT_SL_BUFFER_ATR

# --- HACIM ANOMALISI PARAMETRELERI ---
VOLUME_ROLLING_WINDOW = 20     # Ortalama hacim hesaplama periyodu
VOLUME_TIER1_RATIO = 1.4       # 1.4x ortalama hacim (Orta Anomali)
VOLUME_TIER2_RATIO = 1.8       # 1.8x ortalama hacim (Yuksek Anomali)
VOLUME_TIER3_RATIO = 2.5       # 2.5x ortalama hacim (Klimaks / Ultra Anomali)
VOLUME_ZSCORE_MIN = 1.5        # Minimum Z-Score anomali siniri

# --- ORB (OPENING RANGE BREAKOUT) PARAMETRELERI ---
ORB_ENABLED = True
ORB_ACTIVE_SESSIONS = ("LONDON",)  # ORB only; SFP session rules are independent.
ORB_RANGE_MINUTES = 15         # Acilis araligini belirleyen ilk dakika sayisi (15 dk)

# Seans Saatleri (UTC bazinda - TRT = UTC+3)
# Londra: 07:00 UTC (10:00 TRT)
# New York: 13:30 UTC (16:30 TRT)
# Tokyo: 00:00 UTC (03:00 TRT)
ORB_SESSIONS = {
    "LONDON": {
        "name": "Londra Seansı",
        "timezone": "Europe/London",
        "open_local": "08:00",
        "entry_cutoff_local": "12:00",
        "close_local": "16:30",
        "open_utc": "07:00",
        "close_utc": "15:30",
        "orb_window_end_utc": "07:15",
    },
    "NEW_YORK": {
        "name": "New York Seansı",
        "open_utc": "13:30",
        "close_utc": "21:00",
        "orb_window_end_utc": "13:45",
    },
    "TOKYO": {
        "name": "Tokyo / Asya Seansı",
        "open_utc": "00:00",
        "close_utc": "06:00",
        "orb_window_end_utc": "00:15",
    }
}

WEEKEND_ORB_ENABLED = False        # Hafta sonu kripto yatay bandında sahte kırılımları önlemek için ORB kapalı, yalnızca SFP aktif!
ORB_MIN_BREAKOUT_VOL_RATIO = 2.0    # Kırılım mumu için minimum kurumsal hacim katı (min 2.0x)
ORB_SL_MODE = "MIDPOINT"            # "MIDPOINT" (Range %50) veya "OPPOSITE" (Karsi bant)
ORB_LONDON_ATR_DAYS = 14            # Completed UTC daily true ranges from H1 history
ORB_LONDON_MAX_ASIA_ATR_RATIO = 0.70 # Research hypothesis, not a fitted threshold
ORB_TP1_MULT = 1.0                  # Range yuksekligi x 1.0
ORB_TP2_MULT = 2.0                  # Range yuksekligi x 2.0

# --- TARAMA PERIYODU ---
SCAN_INTERVAL_SECONDS = int(os.getenv("SCAN_INTERVAL_SECONDS", "30"))  # Canli tarama dongusu (saniye)
SIGNAL_COOLDOWN_MINUTES = 45      # Ayni paritede ayni yonde yeni sinyal icin bekleme
MARKET_SIGNAL_MAX_AGE_MINUTES = 20.0   # 15m bar suresi (15 dk) + kapanis sonrasi max 5 dk MARKET giris penceresi
LIMIT_SIGNAL_MAX_AGE_MINUTES = 45.0    # LIMIT/ORB kurulumlari icin tetikleyici mum bayatlik limiti
