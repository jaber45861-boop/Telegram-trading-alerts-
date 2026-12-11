"""TON ZERO — TON meme-coin analysis and paper-trading agent (paper only)."""

from __future__ import annotations

__all__ = ["__version__", "TRADING_MODE"]

__version__ = "1.0.0"

#: Hard server-side invariant. There is no code path in this package that can
#: send, sign, or construct a TON transaction.
TRADING_MODE = "paper_only"
