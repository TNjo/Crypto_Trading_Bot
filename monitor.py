"""Software-emulated SL/TP monitor.

Binance Futures testnet rejects all conditional order types (STOP_MARKET,
TAKE_PROFIT_MARKET, etc.) with error -4120. To still get stop-loss and
take-profit behaviour, this module polls the mark price for every open
trade and fires a MARKET reduceOnly close when a trigger is crossed.
"""
from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
from typing import Callable

from settings import DB_PATH
from trade_ops import close_all, close_tp
from trader import BinanceTestnetTrader

log = logging.getLogger("signalbot.monitor")

POLL_SECONDS = 3


def _fetch_open_trades() -> list[dict]:
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            "SELECT id, pair, direction, entry, stop_loss, "
            "take_profits, orders FROM trades WHERE status = 'open'"
        ).fetchall()
    finally:
        conn.close()

    trades: list[dict] = []
    for r in rows:
        try:
            orders = json.loads(r["orders"] or "{}")
        except Exception:
            orders = {}
        trades.append(
            {
                "id": r["id"],
                "pair": r["pair"],
                "direction": r["direction"],
                "entry": float(r["entry"] or 0),
                "stop_loss": float(r["stop_loss"] or 0),
                "tps": orders.get("take_profits") or [],
            }
        )
    return trades


async def _check_trade(
    trader: BinanceTestnetTrader,
    trade: dict,
    price: float,
    db_log: Callable[[str, str], None],
) -> None:
    is_long = trade["direction"] == "LONG"

    for tp in list(trade["tps"]):
        if tp.get("hit"):
            continue
        tp_price = float(tp["price"])
        triggered = (is_long and price >= tp_price) or (not is_long and price <= tp_price)
        if not triggered:
            continue
        try:
            updated = await asyncio.to_thread(
                close_tp, trader, trade["id"], tp["label"], db_log, "auto"
            )
        except Exception as e:
            db_log("ERROR", f"{tp['label']} close failed for {trade['pair']}: {e}")
            continue
        # Pick up trailed SL immediately so a reversal on the same tick
        # doesn't fall through to the original (wide) stop.
        if updated and updated.get("stop_loss") is not None:
            trade["stop_loss"] = float(updated["stop_loss"])
        if updated and updated.get("status") != "open":
            return

    sl_price = float(trade["stop_loss"]) if trade["stop_loss"] else 0.0
    if sl_price <= 0:
        return
    sl_triggered = (is_long and price <= sl_price) or (not is_long and price >= sl_price)
    if not sl_triggered:
        return
    try:
        await asyncio.to_thread(close_all, trader, trade["id"], db_log, "sl")
    except Exception as e:
        db_log("ERROR", f"SL close failed for {trade['pair']}: {e}")


async def monitor_loop(
    trader: BinanceTestnetTrader,
    db_log: Callable[[str, str], None],
    interval: int = POLL_SECONDS,
) -> None:
    log.info("Monitor loop started (interval=%ss)", interval)
    while True:
        try:
            trades = _fetch_open_trades()
            if trades:
                symbols = {t["pair"].replace("/", "") for t in trades}
                prices: dict[str, float] = {}
                for sym in symbols:
                    try:
                        prices[sym] = await asyncio.to_thread(trader._current_price, sym)
                    except Exception as e:
                        log.warning("Price fetch failed for %s: %s", sym, e)
                for trade in trades:
                    sym = trade["pair"].replace("/", "")
                    price = prices.get(sym)
                    if price is None:
                        continue
                    await _check_trade(trader, trade, price, db_log)
        except Exception as e:
            log.exception("Monitor loop error: %s", e)
        await asyncio.sleep(interval)
