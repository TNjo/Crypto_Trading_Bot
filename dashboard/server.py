from __future__ import annotations

import json
import secrets
import sqlite3
import sys
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, status
from fastapi.responses import FileResponse, JSONResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import config  # noqa: E402
from settings import DB_PATH, get_settings, save_settings  # noqa: E402
from trade_ops import close_all, close_tp  # noqa: E402
from trader import BinanceTestnetTrader  # noqa: E402

app = FastAPI(title="Signal Bot Dashboard")

_security = HTTPBasic()


def _auth(credentials: HTTPBasicCredentials = Depends(_security)) -> str:
    if not config.DASHBOARD_PASSWORD:
        return credentials.username or "anon"
    user_ok = secrets.compare_digest(credentials.username, config.DASHBOARD_USER)
    pass_ok = secrets.compare_digest(credentials.password, config.DASHBOARD_PASSWORD)
    if not (user_ok and pass_ok):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unauthorized",
            headers={"WWW-Authenticate": "Basic"},
        )
    return credentials.username

INDEX_FILE = Path(__file__).parent / "index.html"


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    return conn


def _ensure_tables() -> None:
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


_ensure_tables()


@app.get("/")
def root(_: str = Depends(_auth)):
    if not INDEX_FILE.exists():
        raise HTTPException(404, "index.html missing")
    return FileResponse(str(INDEX_FILE))


@app.get("/api/health")
def health():
    return {"status": "ok"}


_trader: BinanceTestnetTrader | None = None


def _get_trader() -> BinanceTestnetTrader | None:
    global _trader
    if _trader is not None:
        return _trader
    if not config.BINANCE_API_KEY or not config.BINANCE_API_SECRET:
        return None
    _trader = BinanceTestnetTrader(config.BINANCE_API_KEY, config.BINANCE_API_SECRET)
    return _trader


@app.get("/api/balance")
def api_balance(_: str = Depends(_auth)):
    trader = _get_trader()
    if trader is None:
        return {"balance": 0.0, "error": "Binance keys not configured"}
    try:
        bal = trader.get_balance()
        return {"balance": round(float(bal), 2)}
    except Exception as e:
        return {"balance": 0.0, "error": str(e)}


@app.get("/api/trades")
def api_trades(limit: int = 50, _: str = Depends(_auth)):
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT * FROM trades ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
    finally:
        conn.close()

    out = []
    for r in rows:
        item = dict(r)
        for key in ("take_profits", "orders"):
            if item.get(key):
                try:
                    item[key] = json.loads(item[key])
                except (TypeError, json.JSONDecodeError):
                    pass
        out.append(item)
    return out


@app.get("/api/stats")
def api_stats(_: str = Depends(_auth)):
    conn = _connect()
    try:
        total = conn.execute("SELECT COUNT(*) FROM trades").fetchone()[0]
        wins = conn.execute(
            "SELECT COUNT(*) FROM trades WHERE status IN ('tp_hit','closed_win') OR pnl > 0"
        ).fetchone()[0]
        losses = conn.execute(
            "SELECT COUNT(*) FROM trades WHERE status IN ('sl_hit','closed_loss') OR pnl < 0"
        ).fetchone()[0]
        pnl_row = conn.execute("SELECT COALESCE(SUM(pnl),0) FROM trades").fetchone()
        signals_row = conn.execute(
            "SELECT COUNT(*) FROM logs WHERE level = 'SIGNAL'"
        ).fetchone()
    finally:
        conn.close()

    closed = wins + losses
    win_rate = round((wins / closed) * 100, 1) if closed else 0.0
    return {
        "total": int(total),
        "wins": int(wins),
        "losses": int(losses),
        "win_rate": win_rate,
        "total_pnl": round(float(pnl_row[0]), 2),
        "signals_parsed": int(signals_row[0]) if signals_row else 0,
    }


@app.get("/api/logs")
def api_logs(limit: int = 100, _: str = Depends(_auth)):
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT * FROM logs ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
    finally:
        conn.close()
    return [dict(r) for r in rows]


@app.get("/api/settings")
def api_get_settings(_: str = Depends(_auth)):
    return get_settings()


@app.post("/api/settings")
async def api_post_settings(payload: dict, _: str = Depends(_auth)):
    if not isinstance(payload, dict):
        return JSONResponse({"error": "body must be an object"}, status_code=400)
    return save_settings(payload)


def _db_log(level: str, message: str) -> None:
    from datetime import datetime
    conn = sqlite3.connect(str(DB_PATH))
    try:
        with conn:
            conn.execute(
                "INSERT INTO logs (timestamp, level, message) VALUES (?, ?, ?)",
                (datetime.utcnow().isoformat(timespec="seconds"), level, message),
            )
    finally:
        conn.close()


@app.get("/api/open_trades")
def api_open_trades(_: str = Depends(_auth)):
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT id, timestamp, pair, direction, entry, stop_loss, leverage, "
            "take_profits, orders, pnl, status "
            "FROM trades WHERE status = 'open' ORDER BY id DESC"
        ).fetchall()
    finally:
        conn.close()

    trader = _get_trader()
    price_cache: dict[str, float] = {}
    out = []
    for r in rows:
        item = dict(r)
        try:
            item["orders"] = json.loads(item["orders"] or "{}")
        except Exception:
            item["orders"] = {}
        try:
            item["take_profits"] = json.loads(item["take_profits"] or "[]")
        except Exception:
            item["take_profits"] = []

        sym = (item["pair"] or "").replace("/", "")
        price = None
        if trader is not None and sym:
            if sym in price_cache:
                price = price_cache[sym]
            else:
                try:
                    price = trader._current_price(sym)
                    price_cache[sym] = price
                except Exception:
                    price = None
        item["current_price"] = price

        tps = item["orders"].get("take_profits") or []
        total_qty = sum(float(t.get("qty", 0)) for t in tps)
        hit_qty = sum(float(t.get("qty", 0)) for t in tps if t.get("hit"))
        remaining_qty = max(0.0, total_qty - hit_qty)
        item["remaining_qty"] = remaining_qty
        item["total_qty"] = total_qty

        unrealized = 0.0
        if price is not None and item["entry"] and remaining_qty > 0:
            sign = 1.0 if item["direction"] == "LONG" else -1.0
            unrealized = (price - float(item["entry"])) * remaining_qty * sign
        item["unrealized_pnl"] = round(unrealized, 2)

        out.append(item)
    return out


@app.get("/api/closed_trades")
def api_closed_trades(limit: int = 25, _: str = Depends(_auth)):
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT id, timestamp, pair, direction, entry, stop_loss, leverage, "
            "take_profits, orders, pnl, status "
            "FROM trades WHERE status != 'open' ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
    finally:
        conn.close()
    out = []
    for r in rows:
        item = dict(r)
        try:
            item["orders"] = json.loads(item["orders"] or "{}")
        except Exception:
            item["orders"] = {}
        try:
            item["take_profits"] = json.loads(item["take_profits"] or "[]")
        except Exception:
            item["take_profits"] = []
        out.append(item)
    return out


@app.post("/api/trades/{trade_id}/close")
def api_trade_close(trade_id: int, _: str = Depends(_auth)):
    trader = _get_trader()
    if trader is None:
        raise HTTPException(400, "Binance keys not configured")
    try:
        updated = close_all(trader, trade_id, _db_log, reason="manual")
    except LookupError as e:
        raise HTTPException(404, str(e))
    except ValueError as e:
        raise HTTPException(409, str(e))
    except Exception as e:
        raise HTTPException(500, str(e))
    return updated


@app.post("/api/trades/{trade_id}/tp/{label}")
def api_trade_close_tp(trade_id: int, label: str, _: str = Depends(_auth)):
    trader = _get_trader()
    if trader is None:
        raise HTTPException(400, "Binance keys not configured")
    try:
        updated = close_tp(trader, trade_id, label.upper(), _db_log, reason="manual")
    except LookupError as e:
        raise HTTPException(404, str(e))
    except ValueError as e:
        raise HTTPException(409, str(e))
    except Exception as e:
        raise HTTPException(500, str(e))
    return updated
