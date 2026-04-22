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
    "max_tp": 3,
    "split_mode": "equal",
    "max_open_trades": 3,
    "cooldown_minutes": 30,
    "usdt_only": True,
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
