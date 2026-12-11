"""
The thin chat app (Build Plan 2g), for a clone of the repo; the chat itself is penguinbox.chat, which `penguinbox chat` also runs
no agent and no AI key here: the agent runs on the host, and this app only sends messages and shows events
needs SANDBOX_ADMIN_KEY in .env (the same value as on the host)
run from sbx/:
    uv run python -m client.client
"""

import os
import sys

from dotenv import load_dotenv

load_dotenv()   # SANDBOX_ADMIN_KEY and SANDBOX_API

from penguinbox import chat


def main() -> None:
    """Runs the chat with the admin key from .env, against SANDBOX_API (or the default address)."""
    admin_key = os.environ.get("SANDBOX_ADMIN_KEY")
    if not admin_key:
        sys.exit("SANDBOX_ADMIN_KEY is not set; add it to .env (the same value as on the host)")
    chat.run(token=admin_key)


if __name__ == "__main__":
    main()
