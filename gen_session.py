"""Generate a Telethon StringSession for cloud deployments.

Run this ONCE on your laptop. It will ask for your phone + the Telegram
login code, then print a long string. Copy that string and set it as the
TELEGRAM_SESSION_STRING env var on Railway (or wherever you deploy).

After this, the cloud bot logs in to Telegram without needing any files.
"""
from telethon.sync import TelegramClient
from telethon.sessions import StringSession

import config


def main() -> None:
    if not config.TELEGRAM_API_ID or not config.TELEGRAM_API_HASH:
        raise SystemExit(
            "Set TELEGRAM_API_ID and TELEGRAM_API_HASH first "
            "(in .env or your shell environment)."
        )
    print("Opening Telegram login — you'll be asked for your phone + code.\n")
    with TelegramClient(StringSession(), config.TELEGRAM_API_ID, config.TELEGRAM_API_HASH) as client:
        session_str = client.session.save()

    print("\n" + "=" * 60)
    print("COPY THE LINE BELOW and set it as TELEGRAM_SESSION_STRING")
    print("on Railway (or your host). Keep it secret — it logs in as you.")
    print("=" * 60 + "\n")
    print(session_str)
    print()


if __name__ == "__main__":
    main()
