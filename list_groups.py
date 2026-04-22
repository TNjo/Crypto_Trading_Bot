"""Run once to find your Telegram group's numeric ID.

    python list_groups.py

It logs into Telegram using the credentials in config.py, lists every
group/channel you're a member of, and prints:  id  |  title

Copy the numeric id of the target group into TELEGRAM_GROUP in config.py.
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

from telethon import TelegramClient

import config

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

SESSION_FILE = Path(__file__).parent / "session"


async def main() -> None:
    client = TelegramClient(
        str(SESSION_FILE), config.TELEGRAM_API_ID, config.TELEGRAM_API_HASH
    )
    await client.start()
    print(f"{'ID':>16}   Title")
    print("-" * 60)
    async for dialog in client.iter_dialogs():
        if dialog.is_group or dialog.is_channel:
            name = (dialog.name or "").encode("ascii", "replace").decode("ascii")
            print(f"{dialog.id:>16}   {name}")
    await client.disconnect()


if __name__ == "__main__":
    asyncio.run(main())
