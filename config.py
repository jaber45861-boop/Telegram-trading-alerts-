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

STORAGE_FILE = "tokens.json"

# ✅ Warning if CHAT_ID is not set
if not CHAT_ID:
    logger = logging.getLogger(__name__)
    logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(name)s - %(levelname)s - %(message)s')
    logger.warning("CHAT_ID is not configured - Telegram alerts will not be sent. Set CHAT_ID in your environment variables.")
