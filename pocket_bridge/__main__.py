"""CLI entrypoint for `python -m pocket_bridge`."""

from __future__ import annotations

import errno
import logging
import sys

from .bot import PocketBridgeBot
from .config import BridgeConfig


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    try:
        config = BridgeConfig.from_env()
    except ValueError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        print("Run `python setup_wizard.py` to configure PocketBridge.", file=sys.stderr)
        sys.exit(1)

    bot = PocketBridgeBot(config)
    try:
        bot.run()
    except OSError as exc:
        if exc.errno == errno.EADDRINUSE or getattr(exc, "winerror", None) == 10048:
            print(
                "\nPocketBridge is already running in the background! "
                "You do not need to open another copy.",
                file=sys.stderr,
            )
            sys.exit(0)
        raise


if __name__ == "__main__":
    main()
