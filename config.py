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


def _parse_float_list(value: str, default):
    try:
        parts = [float(x.strip()) for x in value.split(",") if x.strip()]
        return parts or default
    except Exception:
        return list(default)


# Tiered / Adaptive Levels (percentages, relative to a reference/last-trade price)
# Buy dip levels: when watching for a buy, alert/record buy when price drops by this % below reference.
BUY_DIP_PCTS_DEFAULT = _parse_float_list(os.getenv("BUY_DIP_PCTS", "1.0,2.0"), [1.0, 2.0])
# Sell tier levels: open-ended above 5% (customizable). Each tier is independent.
SELL_TIER_PCTS_DEFAULT = _parse_float_list(
    os.getenv("SELL_TIER_PCTS", "1.0,2.0,3.0,5.0,8.0,12.0,15.0,20.0"),
    [1.0, 2.0, 3.0, 5.0, 8.0, 12.0, 15.0, 20.0]
)
# After a sell whose profit >= PULLBACK_AFTER_PROFIT_PCT_DEFAULT, arm this dip % below the sell price for the next buy.
POST_SELL_PULLBACK_PCT_DEFAULT = float(os.getenv("POST_SELL_PULLBACK_PCT", "1.0"))
# Profit % threshold that activates adaptive pullback after a sell.
PULLBACK_AFTER_PROFIT_PCT_DEFAULT = float(os.getenv("PULLBACK_AFTER_PROFIT_PCT", "5.0"))
# Sharp drop threshold (%) from reference/peak context used for risk analysis.
SHARP_DROP_PCT_DEFAULT = float(os.getenv("SHARP_DROP_PCT", "15.0"))
# Per-tier cooldown (seconds) to avoid repeating the same tier alert. Defaults to global COOLDOWN_PERIOD.
TIER_COOLDOWN_PERIOD = int(os.getenv("TIER_COOLDOWN_PERIOD", str(COOLDOWN_PERIOD)))

# Pool comparison / safety settings
MIN_LIQUIDITY_USD_DEFAULT = float(os.getenv("MIN_LIQUIDITY_USD", "500"))  # ignore very weak pools
PRICE_IMPACT_REF_USD_DEFAULT = float(os.getenv("PRICE_IMPACT_REF_USD", "100"))  # reference trade size for impact estimate
MAX_POOLS_TO_COMPARE = int(os.getenv("MAX_POOLS_TO_COMPARE", "8"))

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