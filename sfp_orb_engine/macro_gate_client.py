"""
🌺 Begonya 00 - Makro Kapı ve Hiyerarşik Yönetişim İstemcisi
shared/macro_bias_gate.json entegrasyonu ve Yönsel Veto Filtresi
"""

import json
import logging
from datetime import datetime, timezone, timedelta
from typing import Dict, Any, Optional, Callable
from pathlib import Path

from datetime import datetime, timezone
from .config import MACRO_GATE_FILE, SYMBOL_MAP_FILE, is_crypto, MACRO_GATE_MAX_AGE_SECONDS

logger = logging.getLogger("Begonya00.MacroGate")


class MacroGateClient:
    def __init__(self, gate_path: Optional[Path] = None,
                 now: Optional[Callable[[], datetime]] = None):
        self.gate_path = gate_path or MACRO_GATE_FILE
        self._now = now or (lambda: datetime.now(timezone.utc))
        self.symbol_map = self._load_symbol_map()

    def _decision_age(self, value: Any) -> float:
        if not isinstance(value, str) or not value.strip():
            raise ValueError("Missing macro decision timestamp")
        decision_at = datetime.fromisoformat(value.replace("Z", "+00:00"))
        # Legacy production exports use datetime.now(): naive Turkish time.
        if decision_at.tzinfo is None:
            decision_at = decision_at.replace(tzinfo=timezone(timedelta(hours=3)))
        now = self._now()
        if now.tzinfo is None:
            raise ValueError("Macro clock must be timezone aware")
        age = (now - decision_at).total_seconds()
        if age < 0:
            raise ValueError("Future macro decision timestamp")
        if age > MACRO_GATE_MAX_AGE_SECONDS:
            raise ValueError("Expired macro decision timestamp")
        return age

    def _load_symbol_map(self) -> Dict[str, Any]:
        if SYMBOL_MAP_FILE.exists():
            try:
                data = json.loads(SYMBOL_MAP_FILE.read_text(encoding="utf-8"))
                return data.get("mappings", {})
            except Exception as e:
                logger.warning(f"symbol_map.json okunamadi: {e}")
        return {}

    def _normalize_symbol(self, symbol: str) -> str:
        clean = symbol.replace("/", "").replace("-", "").upper()
        if "BTC" in clean:
            return "BTC"
        if "ETH" in clean:
            return "ETH"
        if "SOL" in clean:
            return "SOL"
        if clean in ["QQQ", "SPY", "NAS100"]:
            return "SPX"
        return clean

    def get_macro_state(self) -> Dict[str, Any]:
        """Makro kapı durumunu okur."""
        if not self.gate_path.exists():
            return {
                "active": False,
                "unavailable_reason": "Macro decision file missing",
                "primary_regime": "UNKNOWN",
                "risk_multiplier": 1.0,
                "capital_preservation_mode": False,
                "execution_bias_gates": {},
            }

        try:
            raw = json.loads(self.gate_path.read_text(encoding="utf-8"))
            age = self._decision_age(raw.get("timestamp"))
            return {
                "active": True,
                "decision_age_seconds": age,
                "timestamp": raw.get("timestamp"),
                "primary_regime": raw.get("primary_regime", "Neutral"),
                "volatility_risk_score": raw.get("volatility_risk_score", 0.5),
                "capital_preservation_mode": raw.get("capital_preservation_mode", False),
                "risk_multiplier": float(raw.get("recommended_risk_multiplier", 1.0)),
                "execution_bias_gates": raw.get("execution_bias_gates", {}),
                "deterministic_bias_gates": raw.get("deterministic_execution_bias_gates", {}),
                "gate_conviction_multipliers": raw.get("gate_conviction_multipliers", {}),
                "btc_decoupling_active": bool(raw.get("btc_decoupling_active", False)),
            }
        except Exception as e:
            logger.error(f"Makro kapı JSON okuma hatası: {e}")
            return {
                "active": False,
                "unavailable_reason": str(e),
                "primary_regime": "ERROR",
                "risk_multiplier": 1.0,
                "capital_preservation_mode": False,
                "execution_bias_gates": {},
            }

    def evaluate_gate(self, symbol: str, direction: str) -> Dict[str, Any]:
        """
        Sinyalin makro kapıdan geçip geçemeyeceğini denetler.
        direction: "LONG" veya "SHORT"
        """
        state = self.get_macro_state()
        norm_sym = self._normalize_symbol(symbol)
        gates = state.get("execution_bias_gates", {})
        det_gates = state.get("deterministic_bias_gates", {})
        conv_map = state.get("gate_conviction_multipliers", {}) or {}

        gate_bias = det_gates.get(norm_sym) or gates.get(norm_sym) or "NEUTRAL_RANGE"
        regime = state.get("primary_regime", "Unknown")
        risk_mult = state.get("risk_multiplier", 1.0)
        cap_pres = state.get("capital_preservation_mode", False)

        if not state.get("active"):
            return {
                "allowed": False,
                "decision": "VETO_UNAVAILABLE",
                "reason": state.get("unavailable_reason") or "Makro kapı dosyası aktif veya geçerli değil.",
                "gate_bias": gate_bias,
                "regime": regime,
                "risk_multiplier": 0.0,
            }

        # 1. Sermaye Koruma Modu Kontrolü
        # TradFi sistemik stres devre kesicisi (VIX / Banka / Kredi şoku):
        # Geleneksel piyasalar (Forex, Altın, Endeksler) tamamen kilitlenir.
        # Kripto varlıklar için: BTC/TradFi decoupling aktifse veya hafta sonu seansındaysa
        # kripto TradFi stresinden bağımsız hareket eder (yarım riskle izin verilir).
        is_crypto_sym = is_crypto(symbol)
        btc_decoupled = bool(state.get("btc_decoupling_active", False))
        is_weekend = datetime.now(timezone.utc).weekday() in [5, 6]

        if cap_pres and not (is_crypto_sym and (btc_decoupled or is_weekend)):
            return {
                "allowed": False,
                "decision": "VETO_CAPITAL_PRESERVATION",
                "reason": "Sermaye Koruma Modu (Stres Devre Kesicisi) aktif. Tüm geleneksel piyasa işlemleri engellendi.",
                "gate_bias": gate_bias,
                "regime": regime,
                "risk_multiplier": 0.0,
            }

        # 2. VETO / NO_TRADE / DEFENSIVE_HOLD Kontrolü
        if gate_bias in ["VETO", "CASH", "NO_TRADE", "DEFENSIVE_HOLD", "REDUCE_ONLY"]:
            if is_crypto_sym and (btc_decoupled or is_weekend) and gate_bias == "DEFENSIVE_HOLD":
                gate_bias = "NEUTRAL_RANGE"
            else:
                return {
                    "allowed": False,
                    "decision": "VETO_MACRO",
                    "reason": f"Makro kapı {norm_sym} için {gate_bias} savunma seviyesinde.",
                    "gate_bias": gate_bias,
                    "regime": regime,
                    "risk_multiplier": 0.0,
                }

        effective_mult = (
            round(risk_mult * 0.50, 3)
            if gate_bias == "NEUTRAL_RANGE"
            else round(risk_mult * float(conv_map.get(norm_sym, 1.0)), 3)
        )

        # 2.5. Forex Neutral Range Veto
        # Adli Ledger & Win-Rate Denetimi Bulgusu:
        # Forex piyasasında yönsel makro kanaat olmaksızın girilen NEUTRAL_RANGE işlemleri %27.3 WR ile -11.89R kayba yol açtı.
        # Kriptoda ise NEUTRAL_RANGE işlemleri %73.8 WR ve +29.75R net kazanç ile motorun ana kâr kaynağı oldu.
        # Dolayısıyla Forex varlıklarında NEUTRAL_RANGE kesin olarak engellenir; yalnızca SHORT_ONLY veya LONG_ONLY makro teyidi aranır.
        if not is_crypto_sym and gate_bias == 'NEUTRAL_RANGE':
            return {
                'allowed': False,
                'decision': 'VETO_FOREX_NEUTRAL_RANGE',
                'reason': f'Forex paritesinde ({symbol}) NEUTRAL_RANGE işlemleri yasaklandı; yalnızca SHORT_ONLY veya LONG_ONLY makro teyidi aranır.',
                'gate_bias': gate_bias,
                'regime': regime,
                'risk_multiplier': 0.0,
            }

        # 3. Yönsel İzin Kontrolü
        if direction.upper() == "LONG":
            if gate_bias in ["LONG_ONLY", "NEUTRAL_RANGE"]:
                return {
                    "allowed": True,
                    "decision": "APPROVED",
                    "reason": f"Makro rejim ({regime}) LONG yönüyle uyumlu ({gate_bias}, Risk: {effective_mult}x).",
                    "gate_bias": gate_bias,
                    "regime": regime,
                    "risk_multiplier": effective_mult,
                }
            else:
                return {
                    "allowed": False,
                    "decision": "VETO_DIRECTION_MISMATCH",
                    "reason": f"Makro kapı {norm_sym} için SHORT_ONLY kısıtında. LONG sinyali reddedildi.",
                    "gate_bias": gate_bias,
                    "regime": regime,
                    "risk_multiplier": 0.0,
                }

        elif direction.upper() == "SHORT":
            if gate_bias in ["SHORT_ONLY", "NEUTRAL_RANGE"]:
                return {
                    "allowed": True,
                    "decision": "APPROVED",
                    "reason": f"Makro rejim ({regime}) SHORT yönüyle uyumlu ({gate_bias}, Risk: {effective_mult}x).",
                    "gate_bias": gate_bias,
                    "regime": regime,
                    "risk_multiplier": effective_mult,
                }
            else:
                return {
                    "allowed": False,
                    "decision": "VETO_DIRECTION_MISMATCH",
                    "reason": f"Makro kapı {norm_sym} için LONG_ONLY kısıtında. SHORT sinyali reddedildi.",
                    "gate_bias": gate_bias,
                    "regime": regime,
                    "risk_multiplier": 0.0,
                }

        return {
            "allowed": False,
            "decision": "UNKNOWN_DIRECTION",
            "reason": f"Bilinmeyen yön: {direction}",
            "gate_bias": gate_bias,
            "regime": regime,
            "risk_multiplier": 0.0,
        }
