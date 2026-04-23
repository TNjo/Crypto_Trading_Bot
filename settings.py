import json
import sqlite3

import config

DB_PATH = config.DATA_DIR / "trades.db"

DEFAULTS = {
    "trade_amount": 50.0,
    "risk_pct": 5.0,
    "amount_mode": "fixed",
    "max_leverage": 20,
    "leverage_mode": "cap",
    "max_tp": 4,
    "split_mode": "front",
    "max_open_trades": 3,
    "cooldown_minutes": 30,
    "usdt_only": True,
    "max_sl_to_tp1_ratio": 3.0,
    "max_entry_slippage_frac_of_sl": 0.25,
    "max_loss_usdt": 15.0,
    "breakeven_enabled": True,
    "trailing_sl_enabled": True,
    "breakeven_offset_pct": 0.05,
}


def _connect():
    conn = sqlite3.connect(str(DB_PATH))
    conn.execute(
        "CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT)"
    )
    return conn


def get_settings() -> dict:
    conn = _connect()
    try:
        rows = conn.execute("SELECT key, value FROM settings").fetchall()
    finally:
        conn.close()

    out = dict(DEFAULTS)
    for key, value in rows:
        if key not in DEFAULTS:
            continue
        try:
            out[key] = json.loads(value)
        except (TypeError, json.JSONDecodeError):
            out[key] = value
    return out


def save_settings(new_values: dict) -> dict:
    conn = _connect()
    try:
        with conn:
            for key, value in new_values.items():
                if key not in DEFAULTS:
                    continue
                conn.execute(
                    "INSERT INTO settings (key, value) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (key, json.dumps(value)),
                )
    finally:
        conn.close()
    return get_settings()
