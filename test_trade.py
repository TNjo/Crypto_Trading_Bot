"""Feed the BREV SHORT signal straight into the pipeline and place orders on testnet."""
from __future__ import annotations

import json
import sys
import traceback

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

import config
from parser import parse_signal
from settings import get_settings
from trader import BinanceTestnetTrader

SIGNAL_TEXT = """BREV Sell Short
Entry: Market ( 0.1236 )
Leverage: 20x
Take Profits
TP1: 25%
TP2: 50%
TP3: 75%
TP4: 100%
TP5: 150%
Stop Loss:
0.1330
Use only 5% of capital.
Risk management is key!
"""


def pretty(label: str, obj):
    print(f"\n--- {label} ---")
    print(json.dumps(obj, indent=2, default=str))


def main() -> None:
    signal = parse_signal(SIGNAL_TEXT)
    if signal is None:
        print("Parser returned None — not recognised as a signal.")
        return
    pretty("parsed signal", signal)

    settings = get_settings()
    pretty("settings", settings)

    trader = BinanceTestnetTrader(config.BINANCE_API_KEY, config.BINANCE_API_SECRET)
    print("\ncurrent BREVUSDT price:", trader._current_price("BREVUSDT"))
    print("USDT balance:", trader.get_balance())

    try:
        result = trader.place_trade(signal, settings)
        pretty("trade result", result)
    except Exception as e:
        print("\nTRADE FAILED:", e)
        traceback.print_exc()


if __name__ == "__main__":
    main()
