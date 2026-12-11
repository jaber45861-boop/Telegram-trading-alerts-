"""``python3 -m ton_zero`` starts the paper-only agent API."""

from __future__ import annotations

import sys

from .api.strategy_server import main

if __name__ == "__main__":
    sys.exit(main())
