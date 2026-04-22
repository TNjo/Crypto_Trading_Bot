"""Shared close-position logic used by the monitor and the dashboard API.

Keeping this in one place means a manual close from the UI does *exactly*
what the background monitor would do automatically — same DB updates,
same PnL math, same log lines.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from typing import Callable, Optional

from settings import DB_PATH
from trader import BinanceTestnetTrader


def _pnl(entry: float, close_price: float, qty: float, is_long: bool) -> float:
    sign = 1.0 if is_long else -1.0
    return (close_price - entry) * qty * sign


def _load_trade(trade_id: int) -> Optional[dict]:
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    try:
        r = conn.execute(
            "SELECT id, pair, direction, entry, stop_loss, leverage, "
            "take_profits, orders, pnl, status FROM trades WHERE id = ?",
            (trade_id,),
        ).fetchone()
    finally:
        conn.close()
    if not r:
        return None
    try:
        orders = json.loads(r["orders"] or "{}")
    except Exception:
        orders = {}
    return {
        "id": r["id"],
        "pair": r["pair"],
        "direction": r["direction"],
        "entry": float(r["entry"] or 0),
        "stop_loss": float(r["stop_loss"] or 0),
        "leverage": int(r["leverage"] or 1),
        "orders": orders,
        "pnl": float(r["pnl"] or 0),
        "status": r["status"],
    }


def _save(trade_id: int, orders: dict, pnl: float, status: str) -> None:
    conn = sqlite3.connect(str(DB_PATH))
    try:
        with conn:
            conn.execute(
                "UPDATE trades SET orders = ?, pnl = ?, status = ? WHERE id = ?",
                (json.dumps(orders), pnl, status, trade_id),
            )
    finally:
        conn.close()


def close_tp(
    trader: BinanceTestnetTrader,
    trade_id: int,
    tp_label: str,
    db_log: Callable[[str, str], None],
    reason: str = "auto",
) -> dict:
    """Close one TP's portion of the position. Returns updated trade dict."""
    trade = _load_trade(trade_id)
    if trade is None:
        raise LookupError(f"trade {trade_id} not found")
    if trade["status"] != "open":
        raise ValueError(f"trade {trade_id} is {trade['status']}, not open")

    orders = dict(trade["orders"])
    tps = list(orders.get("take_profits") or [])
    target = next((t for t in tps if t.get("label") == tp_label), None)
    if target is None:
        raise LookupError(f"trade {trade_id} has no {tp_label}")
    if target.get("hit"):
        raise ValueError(f"{tp_label} already hit")

    pair = trade["pair"]
    symbol = pair.replace("/", "")
    is_long = trade["direction"] == "LONG"
    exit_side = "SELL" if is_long else "BUY"
    qty = float(target["qty"])

    close = trader.market_close(symbol, exit_side, qty)
    target["hit"] = True
    target["close_price"] = close["fill_price"]
    target["closed_at"] = datetime.utcnow().isoformat(timespec="seconds")
    target["close_reason"] = reason

    portion_pnl = _pnl(trade["entry"], close["fill_price"], qty, is_long)
    pnl = trade["pnl"] + portion_pnl
    orders["take_profits"] = tps

    tag = "TP" if reason == "auto" else "Manual TP"
    db_log(
        "TRADE",
        f"{tag} {tp_label} — {pair} @ {close['fill_price']} "
        f"{'+' if portion_pnl >= 0 else ''}${portion_pnl:.2f}",
    )

    status = "tp_hit" if all(t.get("hit") for t in tps) else "open"
    if status == "tp_hit":
        db_log("TRADE", f"All TPs hit — {pair} total ${pnl:+.2f}")
    _save(trade_id, orders, pnl, status)
    return _load_trade(trade_id) or {}


def close_all(
    trader: BinanceTestnetTrader,
    trade_id: int,
    db_log: Callable[[str, str], None],
    reason: str = "sl",
) -> dict:
    """Close all remaining qty (treated as SL hit or manual close)."""
    trade = _load_trade(trade_id)
    if trade is None:
        raise LookupError(f"trade {trade_id} not found")
    if trade["status"] != "open":
        raise ValueError(f"trade {trade_id} is {trade['status']}, not open")

    orders = dict(trade["orders"])
    tps = list(orders.get("take_profits") or [])
    all_qty = sum(float(t.get("qty", 0)) for t in tps)
    hit_qty = sum(float(t.get("qty", 0)) for t in tps if t.get("hit"))
    remaining = max(0.0, all_qty - hit_qty)

    pair = trade["pair"]
    symbol = pair.replace("/", "")
    is_long = trade["direction"] == "LONG"
    exit_side = "SELL" if is_long else "BUY"

    pnl = trade["pnl"]
    if remaining > 0:
        close = trader.market_close(symbol, exit_side, remaining)
        portion_pnl = _pnl(trade["entry"], close["fill_price"], remaining, is_long)
        pnl += portion_pnl
        orders["sl_close_price" if reason == "sl" else "manual_close_price"] = close["fill_price"]
        orders["sl_closed_at" if reason == "sl" else "manual_closed_at"] = datetime.utcnow().isoformat(timespec="seconds")
        label = "SL hit" if reason == "sl" else "Manual close"
        db_log(
            "TRADE",
            f"{label} — {pair} @ {close['fill_price']} "
            f"{'+' if portion_pnl >= 0 else ''}${portion_pnl:.2f}",
        )

    status = "sl_hit" if reason == "sl" else "closed"
    _save(trade_id, orders, pnl, status)
    return _load_trade(trade_id) or {}
