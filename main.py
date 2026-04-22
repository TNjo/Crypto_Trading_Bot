from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

from telethon import TelegramClient, events
from telethon.sessions import StringSession

import config
from monitor import monitor_loop
from parser import parse_signal
from settings import DB_PATH, get_settings
from trader import BinanceTestnetTrader

LOG_FILE = config.DATA_DIR / "bot.log"
SESSION_FILE = config.DATA_DIR / "session"


def _build_client() -> TelegramClient:
    if config.TELEGRAM_SESSION_STRING:
        return TelegramClient(
            StringSession(config.TELEGRAM_SESSION_STRING),
            config.TELEGRAM_API_ID,
            config.TELEGRAM_API_HASH,
        )
    return TelegramClient(
        str(SESSION_FILE), config.TELEGRAM_API_ID, config.TELEGRAM_API_HASH
    )

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
    handlers=[
        logging.FileHandler(str(LOG_FILE), encoding="utf-8"),
        logging.StreamHandler(),
    ],
)
log = logging.getLogger("signalbot")


def init_db() -> None:
    conn = sqlite3.connect(str(DB_PATH))
    try:
        with conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS trades (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    pair TEXT NOT NULL,
                    direction TEXT NOT NULL,
                    entry REAL,
                    stop_loss REAL,
                    leverage INTEGER,
                    risk_pct REAL,
                    take_profits TEXT,
                    orders TEXT,
                    status TEXT DEFAULT 'open',
                    pnl REAL DEFAULT 0.0,
                    raw_message TEXT
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    level TEXT NOT NULL,
                    message TEXT NOT NULL
                )
                """
            )
            conn.execute(
                "CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT)"
            )
    finally:
        conn.close()


def db_log(level: str, message: str) -> None:
    conn = sqlite3.connect(str(DB_PATH))
    try:
        with conn:
            conn.execute(
                "INSERT INTO logs (timestamp, level, message) VALUES (?, ?, ?)",
                (datetime.utcnow().isoformat(timespec="seconds"), level, message),
            )
    finally:
        conn.close()
    lvl = {"INFO": logging.INFO, "SIGNAL": logging.INFO, "TRADE": logging.INFO}.get(
        level, logging.ERROR if level == "ERROR" else logging.INFO
    )
    log.log(lvl, "[%s] %s", level, message)


def save_trade(signal: dict, result: dict) -> int:
    conn = sqlite3.connect(str(DB_PATH))
    try:
        with conn:
            cur = conn.execute(
                """
                INSERT INTO trades
                    (timestamp, pair, direction, entry, stop_loss, leverage,
                     risk_pct, take_profits, orders, status, pnl, raw_message)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'open', 0.0, ?)
                """,
                (
                    datetime.utcnow().isoformat(timespec="seconds"),
                    signal["pair"],
                    signal["direction"],
                    result.get("entry_price"),
                    result.get("stop_loss"),
                    result.get("leverage"),
                    signal.get("risk_pct"),
                    json.dumps(signal.get("take_profits", [])),
                    json.dumps(result.get("orders", {})),
                    signal.get("raw", ""),
                ),
            )
            return cur.lastrowid
    finally:
        conn.close()


def count_open_trades() -> int:
    conn = sqlite3.connect(str(DB_PATH))
    try:
        row = conn.execute(
            "SELECT COUNT(*) FROM trades WHERE status = 'open'"
        ).fetchone()
        return int(row[0]) if row else 0
    finally:
        conn.close()


def in_cooldown(pair: str, minutes: int) -> bool:
    if minutes <= 0:
        return False
    cutoff = (datetime.utcnow() - timedelta(minutes=minutes)).isoformat(timespec="seconds")
    conn = sqlite3.connect(str(DB_PATH))
    try:
        row = conn.execute(
            "SELECT COUNT(*) FROM trades WHERE pair = ? AND status = 'sl_hit' "
            "AND timestamp >= ?",
            (pair, cutoff),
        ).fetchone()
        return bool(row and row[0] > 0)
    finally:
        conn.close()


async def run_bot() -> None:
    init_db()

    if not config.TELEGRAM_API_ID or not config.TELEGRAM_API_HASH:
        raise SystemExit("Fill TELEGRAM_API_ID and TELEGRAM_API_HASH in config.py")
    if not config.TELEGRAM_GROUP:
        raise SystemExit("Fill TELEGRAM_GROUP in config.py")

    trader = BinanceTestnetTrader(config.BINANCE_API_KEY, config.BINANCE_API_SECRET)
    client = _build_client()

    db_log("INFO", "Bot starting up")

    @client.on(events.NewMessage(chats=config.TELEGRAM_GROUP))
    async def handler(event):
        text = event.message.message or ""
        signal = parse_signal(text)

        if signal is None:
            db_log("INFO", "Skipped — not a signal")
            return

        pair = signal["pair"]
        direction = signal["direction"]
        lev = signal.get("leverage", 1)
        db_log("SIGNAL", f"Signal — {pair} {direction} {lev}x")

        settings = get_settings()

        s_pairs = (settings.get("pairs") or "").strip() if isinstance(settings.get("pairs"), str) else ""
        if s_pairs:
            allowed = {p.strip().upper() for p in s_pairs.split(",") if p.strip()}
            base = pair.split("/")[0]
            if base not in allowed:
                db_log("INFO", f"Skipped — {base} not in pair filter")
                return

        if settings.get("usdt_only", True) and not pair.endswith("/USDT"):
            db_log("INFO", f"Skipped — {pair} is not USDT")
            return

        if count_open_trades() >= int(settings.get("max_open_trades", 3)):
            db_log("INFO", f"Skipped — max open trades reached for {pair}")
            return

        if in_cooldown(pair, int(settings.get("cooldown_minutes", 0))):
            db_log("INFO", f"Skipped — {pair} in cooldown after SL")
            return

        try:
            result = await asyncio.to_thread(trader.place_trade, signal, settings)
        except Exception as e:
            db_log("ERROR", f"Trade failed for {pair}: {e}")
            return

        trade_id = save_trade(signal, result)
        tps = result.get("orders", {}).get("take_profits", [])
        tp_labels = "–".join([tps[0]["label"], tps[-1]["label"]]) if tps else "no TPs"
        db_log(
            "TRADE",
            f"Order placed #{trade_id} — {result['quantity']} {pair.split('/')[0]} "
            f"@ {result['entry_price']} ({tp_labels})",
        )

    await client.start()
    db_log("INFO", "Telegram client connected")

    monitor_task = asyncio.create_task(monitor_loop(trader, db_log))
    db_log("INFO", "SL/TP monitor started")
    try:
        await client.run_until_disconnected()
    finally:
        monitor_task.cancel()
        try:
            await monitor_task
        except (asyncio.CancelledError, Exception):
            pass


if __name__ == "__main__":
    try:
        asyncio.run(run_bot())
    except KeyboardInterrupt:
        log.info("Bot stopped by user")
