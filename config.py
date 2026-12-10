import logging
import os
from dotenv import load_dotenv

load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN", "")
CHAT_ID = os.getenv("CHAT_ID", "")

# GeckoTerminal API settings
GECKOTERMINAL_BASE_URL = "https://api.geckoterminal.com/api/v2"
NETWORK = "ton"

# Monitoring settings
CHECK_INTERVAL = 45  # seconds
COOLDOWN_PERIOD = 600  # 10 minutes in seconds
RSI_PERIOD = 14
RSI_TIMEFRAME = "minute"
RSI_AGGREGATE = 15
OHLCV_LIMIT = RSI_PERIOD + 5

# Flask settings
PORT = int(os.getenv("PORT", 8080))

# Default tokens configuration
DEFAULT_TOKENS = [
    {
        "name": "VICX",
        "contract": "EQDVeLPpX51gUp-42otm3l0cqUkBsNHEt5Cbuy53CA3pkH76",
        "target_sell_price": 0.00075,
        "trailing_drop_pct": 4.0,
        "rsi_overbought": 70.0
    },
    {
        "name": "FISH",
        "contract": "EQATcUc69sGSCCMSadsVUKdGwM1BMKS-HKCWGPk60xZGg1bP",
        "target_sell_price": 0.0000000025,
        "trailing_drop_pct": 4.0,
        "rsi_overbought": 70.0
    }
]

# Storage file paths (overridable via env — e.g. /tmp on serverless platforms)
STORAGE_FILE = os.getenv("STORAGE_FILE", "tokens.json")

# --- Alert & tiered-level settings (consumed by bot.py) ---
SHARP_DROP_PCT_DEFAULT = 5.0                    # % drop from running peak → sharp-drop alert
BUY_DIP_PCTS_DEFAULT = 5.0                      # % below buy reference → buy-dip alert
SELL_TIER_PCTS_DEFAULT = [5.0, 10.0, 20.0, 30.0]  # profit % → sequential sell tiers
POST_SELL_PULLBACK_PCT_DEFAULT = 3.0            # % pullback from sell price → re-entry alert
PULLBACK_AFTER_PROFIT_PCT_DEFAULT = 10.0        # % profit from ref → arm trailing-retreat watch
TRAILING_PULLBACK_PCT_DEFAULT = 4.0             # % retreat from post-profit peak → alert
TIER_COOLDOWN_PERIOD = 600                      # seconds between level alerts (10 min)
MIN_LIQUIDITY_USD_DEFAULT = 1000.0              # known liquidity below this → skip sharp-drop alert
PRICE_IMPACT_REF_USD_DEFAULT = 10000.0          # reference pool liquidity for impact notes
MAX_POOLS_TO_COMPARE = 5                        # max top pools fetched per token

# ✅ Warning if CHAT_ID is not set
if not CHAT_ID:
    logger = logging.getLogger(__name__)
    logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(name)s - %(levelname)s - %(message)s')
    logger.warning("CHAT_ID is not configured - Telegram alerts will not be sent. Set CHAT_ID in your environment variables.")
