CREATE TABLE IF NOT EXISTS shadow_signals (
    signal_id TEXT PRIMARY KEY,
    timestamp_utc TEXT NOT NULL,
    market_type TEXT NOT NULL,
    symbol TEXT NOT NULL,
    strategy_version TEXT NOT NULL,
    signal_direction TEXT NOT NULL,
    entry_price REAL NOT NULL,
    stop_price REAL NOT NULL,
    tp1_price REAL,
    atr_1h REAL,
    atr_4h REAL,
    btc_4h_atr_pct REAL,
    data_quality_status TEXT NOT NULL,
    arm_b_allowed INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS shadow_trades (
    signal_id TEXT PRIMARY KEY,
    arm TEXT NOT NULL,
    status TEXT NOT NULL,
    net_r REAL,
    mfe_r REAL,
    mae_r REAL,
    ambiguous INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS data_quality_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    checked_at_utc TEXT NOT NULL,
    market_type TEXT NOT NULL,
    symbol TEXT NOT NULL,
    status TEXT NOT NULL,
    details TEXT
);
