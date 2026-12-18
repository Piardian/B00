# Begonya 00 Signal Pipeline Map

## 1. Signal Generation & Filtering
- **SFP Event Producer**: `sfp_orb_engine/sfp_detector.py` — detects Swing Failure Patterns on closed candles.
- **ORB Event Producer**: `sfp_orb_engine/orb_detector.py` & `sfp_orb_engine/orb_session_context.py` — detects Opening Range Breakouts and session context.
- **Candidate Signal Generation**: `sfp_orb_engine/engine.py` — orchestrates market data (`data_provider.py`), SFP/ORB detectors, strict setup rules (`strict_setup.py`), volume anomaly (`volume_anomaly.py`), and news/macro gates (`news_guard.py`, `macro_gate_client.py`).
- **Execution Policy**: `sfp_orb_engine/execution_policy.py` — evaluates live execution eligibility, risk, and policy constraints.
- **Order Intent & Execution**: `sfp_orb_engine/binance_executor.py` & `sfp_orb_engine/binance_entry_lock.py` — submits and tracks USDⓈ-M Futures orders.

## 2. Telemetry & Observation
- **Passive Observer**: `sfp_orb_engine/execution_observer.py` — records bars, macro snapshots, trade snapshots, and `regime_shadow_candidates` into `data/execution_observations.sqlite3`.
- **JSONL Event Bus**: `telemetry/engine_telemetry.jsonl` — high-frequency structured engine telemetry (6.48M+ lines).
- **Shadow Evaluation**: `scripts/evaluate_regime_shadow.py` — evaluates P0–P8 policies on the captured candidate stream without touching production orders.
