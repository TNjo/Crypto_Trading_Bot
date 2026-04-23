from __future__ import annotations

import math
from typing import Any

from binance.client import Client
from binance.enums import (
    FUTURE_ORDER_TYPE_LIMIT,
    FUTURE_ORDER_TYPE_MARKET,
    FUTURE_ORDER_TYPE_STOP_MARKET,
    FUTURE_ORDER_TYPE_TAKE_PROFIT_MARKET,
    SIDE_BUY,
    SIDE_SELL,
    TIME_IN_FORCE_GTC,
)


class BinanceTestnetTrader:
    def __init__(self, api_key: str, api_secret: str):
        self.client = Client(api_key, api_secret, testnet=True)
        self.client.FUTURES_URL = "https://testnet.binancefuture.com/fapi"
        self._symbol_cache: dict[str, dict] = {}

    def _symbol_info(self, symbol: str) -> dict:
        if symbol in self._symbol_cache:
            return self._symbol_cache[symbol]
        info = self.client.futures_exchange_info()
        for s in info.get("symbols", []):
            if s["symbol"] == symbol:
                self._symbol_cache[symbol] = s
                return s
        raise ValueError(f"Symbol {symbol} not found on Binance Futures Testnet")

    @staticmethod
    def _round_step(value: float, step: float) -> float:
        if step <= 0:
            return value
        precision = max(0, int(round(-math.log10(step)))) if step < 1 else 0
        rounded = math.floor(value / step) * step
        return float(f"{rounded:.{precision}f}")

    def _price_tick(self, sym: dict) -> float:
        for f in sym["filters"]:
            if f["filterType"] == "PRICE_FILTER":
                return float(f["tickSize"])
        return 0.0001

    def _qty_step(self, sym: dict) -> float:
        for f in sym["filters"]:
            if f["filterType"] == "LOT_SIZE":
                return float(f["stepSize"])
        return 0.001

    def get_balance(self) -> float:
        balances = self.client.futures_account_balance()
        for b in balances:
            if b.get("asset") == "USDT":
                return float(b.get("balance", 0.0))
        return 0.0

    def get_open_positions(self) -> list[dict]:
        positions = self.client.futures_position_information()
        return [p for p in positions if float(p.get("positionAmt", 0)) != 0]

    def cancel_all_orders(self, symbol: str) -> None:
        self.client.futures_cancel_all_open_orders(symbol=symbol)

    def _current_price(self, symbol: str) -> float:
        ticker = self.client.futures_symbol_ticker(symbol=symbol)
        return float(ticker["price"])

    def _emergency_close(self, symbol: str, exit_side: str, qty: float) -> None:
        """After a partial failure, cancel pending orders and flatten the position."""
        try:
            self.client.futures_cancel_all_open_orders(symbol=symbol)
        except Exception:
            pass
        try:
            self.client.futures_create_order(
                symbol=symbol, side=exit_side, type=FUTURE_ORDER_TYPE_MARKET,
                quantity=qty, reduceOnly=True,
            )
        except Exception:
            pass

    @staticmethod
    def _split_weights(n: int, mode: str) -> list[float]:
        if n <= 0:
            return []
        if mode == "front":
            raw = [n - i for i in range(n)]
        elif mode == "back":
            raw = [i + 1 for i in range(n)]
        else:
            raw = [1.0] * n
        total = sum(raw)
        return [w / total for w in raw]

    @staticmethod
    def _resolve_leverage(signal_lev: int, settings: dict) -> int:
        mode = settings.get("leverage_mode", "cap")
        cap = int(settings.get("max_leverage", 20))
        sig = int(signal_lev or 1)
        if mode == "fixed":
            return max(1, cap)
        if mode == "signal":
            return max(1, sig)
        return max(1, min(sig, cap))

    def place_trade(self, signal: dict, settings: dict) -> dict:
        pair = signal["pair"]
        base, quote = pair.split("/")
        symbol = f"{base}{quote}"

        sym = self._symbol_info(symbol)
        if sym.get("status") != "TRADING":
            raise ValueError(
                f"{symbol} is not in TRADING status on testnet (status={sym.get('status')})"
            )
        supported = set(sym.get("orderTypes") or [])
        required = {"MARKET", "STOP_MARKET", "TAKE_PROFIT_MARKET"}
        missing = required - supported
        if missing:
            raise ValueError(
                f"{symbol} does not support required order types on testnet "
                f"(missing: {sorted(missing)}). Skipping — this pair likely needs the Algo Order API."
            )
        qty_step = self._qty_step(sym)
        price_tick = self._price_tick(sym)

        leverage = self._resolve_leverage(signal.get("leverage", 1), settings)
        try:
            self.client.futures_change_leverage(symbol=symbol, leverage=leverage)
        except Exception:
            pass

        direction = signal["direction"]
        is_long = direction == "LONG"
        entry_side = SIDE_BUY if is_long else SIDE_SELL
        exit_side = SIDE_SELL if is_long else SIDE_BUY

        current_price = self._current_price(symbol)
        signal_entry = signal.get("entry")
        entry_price = signal_entry or current_price

        if entry_price <= 0:
            raise ValueError("Invalid entry price")

        sl_price = signal["stop_loss"]
        if sl_price is None or sl_price <= 0:
            raise ValueError("Signal missing stop_loss")
        sl_dist = abs(entry_price - sl_price)
        if sl_dist <= 0:
            raise ValueError("Stop loss equals entry — invalid")

        # Slippage guard: skip if current price already moved against us by a
        # meaningful fraction of the SL distance. With high leverage a stale
        # signal can enter within striking distance of its own SL.
        if signal_entry is not None:
            slip_frac = float(settings.get("max_entry_slippage_frac_of_sl", 0.25))
            max_slip = sl_dist * max(0.0, slip_frac)
            adverse = (current_price - signal_entry) if is_long else (signal_entry - current_price)
            if adverse > max_slip:
                raise ValueError(
                    f"slippage guard: current {current_price} is {adverse:.6g} past signal entry "
                    f"{signal_entry} ({adverse / sl_dist:.0%} of SL distance, cap {slip_frac:.0%})"
                )

        balance = self.get_balance()
        mode = settings.get("amount_mode", "fixed")
        if mode == "pct":
            usdt = balance * float(settings.get("risk_pct", 5)) / 100.0
        elif mode == "signal":
            sig_risk = signal.get("risk_pct") or settings.get("risk_pct", 5)
            usdt = balance * float(sig_risk) / 100.0
        else:
            usdt = float(settings.get("trade_amount", 50))

        raw_qty = (usdt / entry_price) * leverage

        # Per-trade loss cap: scale qty down so worst-case SL loss stays under
        # max_loss_usdt. Without this, a signal with a wide SL + high leverage
        # can lose many multiples of the nominal margin in one go.
        max_loss = float(settings.get("max_loss_usdt", 0) or 0)
        if max_loss > 0:
            cap_qty = max_loss / sl_dist
            if cap_qty < raw_qty:
                raw_qty = cap_qty

        qty = self._round_step(raw_qty, qty_step)
        if qty <= 0:
            raise ValueError(f"Calculated qty too small: {raw_qty}")

        max_tp = int(settings.get("max_tp", 3))
        tps_in = signal.get("take_profits") or []
        tps: list[dict] = []
        for tp in tps_in[:max_tp]:
            price = tp.get("price")
            pct = tp.get("pct")
            if price is None and pct is not None:
                price_move = pct / 100.0 / max(1, leverage)
                if is_long:
                    price = entry_price * (1 + price_move)
                else:
                    price = entry_price * (1 - price_move)
            if price is None:
                continue
            price = self._round_step(price, price_tick)
            tps.append({"label": tp["label"], "price": price, "pct": pct})

        # R:R sanity check: reject trades where the SL is much further from
        # entry than TP1. These have negative expectancy even with a high
        # TP1 hit rate — one SL wipes out many TP1 wins.
        if tps:
            tp1_dist = abs(entry_price - tps[0]["price"])
            if tp1_dist > 0:
                max_ratio = float(settings.get("max_sl_to_tp1_ratio", 0) or 0)
                ratio = sl_dist / tp1_dist
                if max_ratio > 0 and ratio > max_ratio:
                    raise ValueError(
                        f"R:R guard: SL distance {sl_dist:.6g} is {ratio:.2f}x TP1 distance "
                        f"{tp1_dist:.6g} (cap {max_ratio:.2f}x)"
                    )

        weights = self._split_weights(len(tps), settings.get("split_mode", "equal"))
        tp_qtys: list[float] = []
        remaining = qty
        for i, w in enumerate(weights):
            if i == len(weights) - 1:
                q = self._round_step(remaining, qty_step)
            else:
                q = self._round_step(qty * w, qty_step)
                remaining -= q
            tp_qtys.append(q)

        # Only the entry is a real Binance order. SL/TPs are simulated in software
        # because Binance Futures testnet rejects all conditional order types (-4120).
        orders: dict[str, Any] = {"entry": None, "stop_loss": None, "take_profits": []}

        try:
            if signal.get("entry_type") == "MARKET" or signal.get("entry") is None:
                entry_order = self.client.futures_create_order(
                    symbol=symbol,
                    side=entry_side,
                    type=FUTURE_ORDER_TYPE_MARKET,
                    quantity=qty,
                )
            else:
                limit_price = self._round_step(entry_price, price_tick)
                entry_order = self.client.futures_create_order(
                    symbol=symbol,
                    side=entry_side,
                    type=FUTURE_ORDER_TYPE_LIMIT,
                    quantity=qty,
                    price=limit_price,
                    timeInForce=TIME_IN_FORCE_GTC,
                )
        except Exception as e:
            raise RuntimeError(f"ENTRY order failed for {symbol} ({direction}, qty={qty}): {e}") from e
        orders["entry"] = entry_order.get("orderId")

        fill_price = float(entry_order.get("avgPrice") or 0)
        if fill_price <= 0:
            try:
                filled = self.client.futures_get_order(symbol=symbol, orderId=entry_order["orderId"])
                fill_price = float(filled.get("avgPrice") or 0)
            except Exception:
                pass
        if fill_price <= 0:
            fill_price = current_price

        sl_price = self._round_step(sl_price, price_tick)
        for tp, tp_qty in zip(tps, tp_qtys):
            if tp_qty <= 0:
                continue
            orders["take_profits"].append(
                {"label": tp["label"], "price": tp["price"], "qty": tp_qty, "hit": False}
            )

        return {
            "symbol": symbol,
            "direction": direction,
            "leverage": leverage,
            "entry_price": fill_price,
            "quantity": qty,
            "stop_loss": sl_price,
            "orders": orders,
        }

    def market_close(self, symbol: str, exit_side: str, qty: float) -> dict:
        """Close (or partially close) a position at market. Returns the fill price."""
        order = self.client.futures_create_order(
            symbol=symbol,
            side=exit_side,
            type=FUTURE_ORDER_TYPE_MARKET,
            quantity=qty,
            reduceOnly=True,
        )
        fill_price = float(order.get("avgPrice") or 0)
        if fill_price <= 0:
            try:
                filled = self.client.futures_get_order(symbol=symbol, orderId=order["orderId"])
                fill_price = float(filled.get("avgPrice") or 0)
            except Exception:
                pass
        if fill_price <= 0:
            fill_price = self._current_price(symbol)
        return {"orderId": order.get("orderId"), "fill_price": fill_price, "qty": qty}
