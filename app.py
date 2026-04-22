"""Unified entrypoint: Telegram bot + SL/TP monitor + dashboard in one process.

Used for cloud deployments (Railway, Render, etc.) where running two
separate services wastes resources. Locally you can still run main.py and
dashboard/server.py separately if you prefer.
"""
from __future__ import annotations

import asyncio

import uvicorn

import config
from dashboard import server as dashboard_server  # noqa: F401  (registers routes)
from main import (
    _build_client,
    count_open_trades,
    db_log,
    in_cooldown,
    init_db,
    log,
    save_trade,
)
from monitor import monitor_loop
from parser import parse_signal
from settings import get_settings
from telethon import events
from trader import BinanceTestnetTrader


async def _run_web() -> None:
    cfg = uvicorn.Config(
        dashboard_server.app,
        host="0.0.0.0",
        port=config.PORT,
        log_level="info",
        access_log=False,
    )
    server = uvicorn.Server(cfg)
    await server.serve()


async def _run_bot() -> None:
    init_db()

    if not config.TELEGRAM_API_ID or not config.TELEGRAM_API_HASH:
        raise SystemExit("TELEGRAM_API_ID and TELEGRAM_API_HASH must be set")
    if not config.TELEGRAM_GROUP:
        raise SystemExit("TELEGRAM_GROUP must be set")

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


async def main() -> None:
    web = asyncio.create_task(_run_web(), name="web")
    bot = asyncio.create_task(_run_bot(), name="bot")
    done, pending = await asyncio.wait(
        {web, bot}, return_when=asyncio.FIRST_EXCEPTION
    )
    for task in pending:
        task.cancel()
    for task in done:
        exc = task.exception()
        if exc:
            raise exc


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        log.info("Stopped by user")
