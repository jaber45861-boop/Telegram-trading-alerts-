from __future__ import annotations

import logging
import os
import re
import sqlite3
import threading
import time
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from urllib.parse import quote

import requests
import telebot
from telebot import types
from colorama import Fore, Style, init

init(autoreset=True)

# ضع بيانات البوت هنا، أو مررها كمتغيرات بيئة.
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
IMPORT_PLACEHOLDER_TOKEN = "0:import-placeholder"


def valid_bot_token(token: str) -> bool:
    """يتحقق من الشكل الأساسي لتوكن Telegram قبل تمريره إلى telebot."""
    head, sep, tail = token.partition(":")
    return bool(sep) and head.isdigit() and bool(tail) and not any(c.isspace() for c in token)
ADMIN_IDS_RAW = os.getenv("ADMIN_IDS", "").strip()
ADMIN_IDS = {
    int(item.strip())
    for item in ADMIN_IDS_RAW.split(",")
    if item.strip().isdigit()
}

DB_PATH = Path(os.getenv("DB_PATH", "./data/ton_meme_trader.sqlite3"))
POLL_SECONDS = max(30, int(os.getenv("POLL_SECONDS", "60")))
ALERT_COOLDOWN_SECONDS = max(60, int(os.getenv("ALERT_COOLDOWN_SECONDS", "300")))
REQUEST_TIMEOUT = 12
DEXSCREENER_BASE = "https://api.dexscreener.com"
STONFI_BASE = "https://app.ston.fi"
WEBAPP_URL = os.getenv("WEBAPP_URL", "").strip()
TON_CHAIN = "ton"
TON_NATIVE = "ton"
MAX_WATCHLIST = 30
MAX_TOKEN_ADDRESS_LENGTH = 128

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s | %(levelname)s | %(threadName)s | %(message)s",
)
log = logging.getLogger("ton-meme-trader")

SESSION = requests.Session()
SESSION.headers.update({"User-Agent": "TON-Meme-Trader/1.0"})


class MarketDataError(RuntimeError):
    pass


@dataclass(frozen=True)
class TokenMarket:
    address: str
    name: str
    symbol: str
    price_usd: Decimal
    liquidity_usd: Decimal
    volume_24h: Decimal
    change_24h: Decimal
    market_cap: Decimal
    fdv: Decimal
    dex_id: str
    pair_address: str
    url: str
    price_native: str

    @classmethod
    def from_pair(cls, pair: dict[str, Any]) -> "TokenMarket":
        base = pair.get("baseToken") or {}
        quote_token = pair.get("quoteToken") or {}
        token = base if str(base.get("address", "")).lower() != TON_NATIVE else quote_token
        address = str(token.get("address", "")).strip()
        if not address:
            raise MarketDataError("عنوان العملة غير موجود في بيانات السوق.")
        return cls(
            address=address,
            name=str(token.get("name") or "Unknown"),
            symbol=str(token.get("symbol") or "???"),
            price_usd=to_decimal(pair.get("priceUsd")),
            liquidity_usd=to_decimal((pair.get("liquidity") or {}).get("usd")),
            volume_24h=to_decimal((pair.get("volume") or {}).get("h24")),
            change_24h=to_decimal((pair.get("priceChange") or {}).get("h24")),
            market_cap=to_decimal(pair.get("marketCap")),
            fdv=to_decimal(pair.get("fdv")),
            dex_id=str(pair.get("dexId") or "Unknown"),
            pair_address=str(pair.get("pairAddress") or ""),
            url=str(pair.get("url") or ""),
            price_native=str(pair.get("priceNative") or "—"),
        )


def to_decimal(value: Any) -> Decimal:
    try:
        if value is None or value == "":
            return Decimal("0")
        result = Decimal(str(value))
        return result if result.is_finite() else Decimal("0")
    except (InvalidOperation, ValueError, TypeError):
        return Decimal("0")


def money(value: Decimal) -> str:
    return f"${value:,.8f}" if abs(value) < 1 else f"${value:,.2f}"


def compact_money(value: Decimal) -> str:
    if value >= Decimal("1000000000"):
        return f"${value / Decimal('1000000000'):.2f}B"
    if value >= Decimal("1000000"):
        return f"${value / Decimal('1000000'):.2f}M"
    if value >= Decimal("1000"):
        return f"${value / Decimal('1000'):.2f}K"
    return f"${value:.2f}"


def valid_address(address: str) -> bool:
    value = address.strip()
    return 10 <= len(value) <= MAX_TOKEN_ADDRESS_LENGTH and bool(
        re.fullmatch(r"[A-Za-z0-9_:\-]+", value)
    )


class DexScreener:
    def _get(self, path: str, params: dict[str, str] | None = None) -> dict[str, Any]:
        try:
            response = SESSION.get(
                f"{DEXSCREENER_BASE}{path}",
                params=params,
                timeout=REQUEST_TIMEOUT,
            )
            response.raise_for_status()
            data = response.json()
            if not isinstance(data, dict):
                raise MarketDataError("استجابة غير متوقعة من مزود السوق.")
            return data
        except requests.RequestException as exc:
            raise MarketDataError(f"تعذر الاتصال بمزود بيانات السوق: {exc}") from exc
        except ValueError as exc:
            raise MarketDataError("تعذر قراءة بيانات السوق.") from exc

    @staticmethod
    def _ton_pairs(data: dict[str, Any]) -> list[dict[str, Any]]:
        pairs = data.get("pairs") or []
        return [
            pair for pair in pairs
            if str(pair.get("chainId", "")).lower() == TON_CHAIN
            and pair.get("baseToken")
            and pair.get("pairAddress")
        ]

    def token(self, address: str) -> TokenMarket:
        if not valid_address(address):
            raise MarketDataError("عنوان العقد غير صالح. أرسل عنوان Jetton صحيحاً.")
        data = self._get(f"/latest/dex/tokens/{quote(address, safe='')}")
        pairs = self._ton_pairs(data)
        if not pairs:
            raise MarketDataError("لم أعثر على زوج تداول لهذه العملة على شبكة TON.")
        pairs.sort(
            key=lambda pair: to_decimal((pair.get("liquidity") or {}).get("usd")),
            reverse=True,
        )
        return TokenMarket.from_pair(pairs[0])

    def search(self, query: str, limit: int = 8) -> list[TokenMarket]:
        data = self._get("/latest/dex/search", {"q": query[:100]})
        pairs = self._ton_pairs(data)
        pairs.sort(
            key=lambda pair: to_decimal((pair.get("liquidity") or {}).get("usd")),
            reverse=True,
        )
        results: list[TokenMarket] = []
        seen: set[str] = set()
        for pair in pairs:
            try:
                market = TokenMarket.from_pair(pair)
            except MarketDataError:
                continue
            key = market.address.lower()
            if key not in seen:
                seen.add(key)
                results.append(market)
            if len(results) >= limit:
                break
        return results


class Store:
    def __init__(self, path: Path):
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        with self.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS users (
                    user_id INTEGER PRIMARY KEY,
                    paper_balance TEXT NOT NULL DEFAULT '1000',
                    created_at INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS watchlist (
                    user_id INTEGER NOT NULL,
                    address TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    name TEXT NOT NULL,
                    last_price TEXT NOT NULL DEFAULT '0',
                    alert_percent TEXT NOT NULL DEFAULT '10',
                    last_alert_at INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (user_id, address)
                );
                CREATE TABLE IF NOT EXISTS paper_trades (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    address TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    side TEXT NOT NULL,
                    amount_usd TEXT NOT NULL,
                    quantity TEXT NOT NULL,
                    price_usd TEXT NOT NULL,
                    created_at INTEGER NOT NULL
                );
            """)

    def connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=20)
        db.row_factory = sqlite3.Row
        return db

    def ensure_user(self, user_id: int) -> None:
        with self.lock, self.connect() as db:
            db.execute(
                "INSERT OR IGNORE INTO users(user_id, created_at) VALUES(?, ?)",
                (user_id, int(time.time())),
            )

    def watch(self, user_id: int, market: TokenMarket) -> bool:
        with self.lock, self.connect() as db:
            count = db.execute(
                "SELECT COUNT(*) FROM watchlist WHERE user_id=?", (user_id,)
            ).fetchone()[0]
            exists = db.execute(
                "SELECT 1 FROM watchlist WHERE user_id=? AND address=?",
                (user_id, market.address),
            ).fetchone()
            if not exists and count >= MAX_WATCHLIST:
                raise ValueError(f"الحد الأقصى لقائمة المراقبة هو {MAX_WATCHLIST} عملة.")
            db.execute("""
                INSERT INTO watchlist(user_id,address,symbol,name,last_price)
                VALUES(?,?,?,?,?)
                ON CONFLICT(user_id,address) DO UPDATE SET
                    symbol=excluded.symbol,
                    name=excluded.name
            """, (user_id, market.address, market.symbol, market.name, str(market.price_usd)))
            return not bool(exists)

    def unwatch(self, user_id: int, address: str) -> bool:
        with self.lock, self.connect() as db:
            cur = db.execute(
                "DELETE FROM watchlist WHERE user_id=? AND lower(address)=lower(?)",
                (user_id, address),
            )
            return cur.rowcount > 0

    def watches(self) -> list[sqlite3.Row]:
        with self.lock, self.connect() as db:
            return db.execute("SELECT * FROM watchlist").fetchall()

    def watchlist(self, user_id: int) -> list[sqlite3.Row]:
        with self.lock, self.connect() as db:
            return db.execute(
                "SELECT * FROM watchlist WHERE user_id=? ORDER BY symbol",
                (user_id,),
            ).fetchall()

    def set_alert(self, user_id: int, address: str, percent: Decimal) -> bool:
        with self.lock, self.connect() as db:
            cur = db.execute(
                "UPDATE watchlist SET alert_percent=? WHERE user_id=? AND lower(address)=lower(?)",
                (str(percent), user_id, address),
            )
            return cur.rowcount > 0

    def update_price(self, user_id: int, address: str, price: Decimal, alert_at: int | None = None) -> None:
        with self.lock, self.connect() as db:
            if alert_at is None:
                db.execute(
                    "UPDATE watchlist SET last_price=? WHERE user_id=? AND address=?",
                    (str(price), user_id, address),
                )
            else:
                db.execute(
                    "UPDATE watchlist SET last_price=?,last_alert_at=? WHERE user_id=? AND address=?",
                    (str(price), alert_at, user_id, address),
                )

    def paper_buy(self, user_id: int, market: TokenMarket, amount: Decimal) -> Decimal:
        if amount <= 0 or market.price_usd <= 0:
            raise ValueError("المبلغ أو السعر غير صالح.")
        with self.lock, self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            user = db.execute(
                "SELECT paper_balance FROM users WHERE user_id=?", (user_id,)
            ).fetchone()
            if not user:
                db.execute(
                    "INSERT INTO users(user_id,created_at) VALUES(?,?)",
                    (user_id, int(time.time())),
                )
                balance = Decimal("1000")
            else:
                balance = Decimal(user["paper_balance"])
            if amount > balance:
                raise ValueError(f"رصيدك التجريبي غير كافٍ. المتاح: {money(balance)}")
            quantity = amount / market.price_usd
            db.execute(
                "UPDATE users SET paper_balance=? WHERE user_id=?",
                (str(balance - amount), user_id),
            )
            db.execute("""
                INSERT INTO paper_trades(user_id,address,symbol,side,amount_usd,quantity,price_usd,created_at)
                VALUES(?,?,?,?,?,?,?,?)
            """, (user_id, market.address, market.symbol, "BUY", str(amount),
                  str(quantity), str(market.price_usd), int(time.time())))
            return quantity

    def paper_sell(self, user_id: int, market: TokenMarket, amount_usd: Decimal) -> tuple[Decimal, Decimal]:
        if amount_usd <= 0 or market.price_usd <= 0:
            raise ValueError("المبلغ أو السعر غير صالح.")
        with self.lock, self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            buys = db.execute("""
                SELECT amount_usd,quantity FROM paper_trades
                WHERE user_id=? AND lower(address)=lower(?) AND side='BUY'
                ORDER BY id
            """, (user_id, market.address)).fetchall()
            sells = db.execute("""
                SELECT quantity FROM paper_trades
                WHERE user_id=? AND lower(address)=lower(?) AND side='SELL'
            """, (user_id, market.address)).fetchall()
            bought_qty = sum((Decimal(row["quantity"]) for row in buys), Decimal(0))
            sold_qty = sum((Decimal(row["quantity"]) for row in sells), Decimal(0))
            available_qty = bought_qty - sold_qty
            available_value = available_qty * market.price_usd
            if amount_usd > available_value:
                raise ValueError(f"قيمة الكمية المتاحة للبيع تقريباً {money(available_value)}.")
            quantity = amount_usd / market.price_usd
            cost_basis = sum(
                (Decimal(row["amount_usd"]) for row in buys), Decimal(0)
            )
            average_cost = cost_basis / bought_qty if bought_qty else Decimal(0)
            realized = (market.price_usd - average_cost) * quantity
            user = db.execute(
                "SELECT paper_balance FROM users WHERE user_id=?", (user_id,)
            ).fetchone()
            balance = Decimal(user["paper_balance"] if user else "1000")
            db.execute(
                "UPDATE users SET paper_balance=? WHERE user_id=?",
                (str(balance + amount_usd), user_id),
            )
            db.execute("""
                INSERT INTO paper_trades(user_id,address,symbol,side,amount_usd,quantity,price_usd,created_at)
                VALUES(?,?,?,?,?,?,?,?)
            """, (user_id, market.address, market.symbol, "SELL", str(amount_usd),
                  str(quantity), str(market.price_usd), int(time.time())))
            return quantity, realized

    def portfolio(self, user_id: int) -> tuple[Decimal, list[sqlite3.Row]]:
        self.ensure_user(user_id)
        with self.lock, self.connect() as db:
            user = db.execute(
                "SELECT paper_balance FROM users WHERE user_id=?", (user_id,)
            ).fetchone()
            holdings = db.execute("""
                SELECT address,symbol,
                    SUM(CASE WHEN side='BUY' THEN CAST(quantity AS REAL)
                             ELSE -CAST(quantity AS REAL) END) AS quantity,
                    SUM(CASE WHEN side='BUY' THEN CAST(amount_usd AS REAL)
                             ELSE -CAST(amount_usd AS REAL) END) AS net_cost
                FROM paper_trades WHERE user_id=?
                GROUP BY lower(address),symbol
                HAVING quantity > 0.000000000001
            """, (user_id,)).fetchall()
            return Decimal(user["paper_balance"]), holdings

    def recent_trades(self, user_id: int, limit: int = 10) -> list[sqlite3.Row]:
        with self.lock, self.connect() as db:
            return db.execute("""
                SELECT * FROM paper_trades WHERE user_id=?
                ORDER BY id DESC LIMIT ?
            """, (user_id, limit)).fetchall()


store = Store(DB_PATH)
market_api = DexScreener()
# telebot يرفض التوكن غير الصالح عند الإنشاء، وهذا يمنع استيراد الوحدة
# (والاختبارات) قبل ضبط BOT_TOKEN. نستخدم توكن بديلاً صالح الشكل ونتحقق في run().
bot = telebot.TeleBot(
    BOT_TOKEN if valid_bot_token(BOT_TOKEN) else IMPORT_PLACEHOLDER_TOKEN,
    parse_mode="HTML",
    threaded=True,
    num_threads=8,
)


def user_id_of(message: Any) -> int:
    return int(message.from_user.id)


def token_keyboard(market: TokenMarket, user_id: int) -> types.InlineKeyboardMarkup:
    keyboard = types.InlineKeyboardMarkup(row_width=2)
    keyboard.add(
        types.InlineKeyboardButton("➕ مراقبة", callback_data=f"watch:{market.address}"),
        types.InlineKeyboardButton("🧪 شراء تجريبي", callback_data=f"paperbuy:{market.address}"),
    )
    keyboard.add(
        types.InlineKeyboardButton("🔄 تحديث السعر", callback_data=f"refresh:{market.address}"),
        types.InlineKeyboardButton("🌐 فتح STON.fi", url=stonfi_url(market.address)),
    )
    return keyboard


def stonfi_url(address: str) -> str:
    # رابط فتح واجهة STON.fi؛ لا يتم توقيع أو إرسال أي معاملة من البوت.
    return f"{STONFI_BASE}/swap?chartVisible=false&ft=TON&tt={quote(address, safe='')}"


def market_text(market: TokenMarket) -> str:
    change = market.change_24h
    trend = "🟢" if change >= 0 else "🔴"
    return (
        f"🪙 <b>{html_escape(market.name)} ({html_escape(market.symbol)})</b>\n"
        f"<code>{html_escape(market.address)}</code>\n\n"
        f"💵 السعر: <b>{money(market.price_usd)}</b>\n"
        f"📊 التغير 24 ساعة: {trend} <b>{change:+.2f}%</b>\n"
        f"💧 السيولة: <b>{compact_money(market.liquidity_usd)}</b>\n"
        f"📦 حجم التداول 24س: <b>{compact_money(market.volume_24h)}</b>\n"
        f"🏷 القيمة السوقية: <b>{compact_money(market.market_cap)}</b>\n"
        f"🏦 FDV: <b>{compact_money(market.fdv)}</b>\n"
        f"🔁 DEX: <b>{html_escape(market.dex_id)}</b>\n\n"
        f"⚠️ بيانات السوق قد تتأخر، والسيولة المنخفضة والانزلاق السعري ومخاطر العقود قد تؤدي لخسارة المال."
    )


def html_escape(value: str) -> str:
    return (value.replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;"))


def safe_send(chat_id: int, text: str, **kwargs: Any) -> None:
    try:
        bot.send_message(chat_id, text, **kwargs)
    except Exception:
        log.exception("Failed to send Telegram message to %s", chat_id)


def main_keyboard() -> types.ReplyKeyboardMarkup:
    keyboard = types.ReplyKeyboardMarkup(resize_keyboard=True)
    keyboard.row("🔎 بحث عن عملة", "📈 سعر عقد")
    keyboard.row("⭐ قائمة المراقبة", "🧪 المحفظة التجريبية")
    keyboard.row("📜 سجل الصفقات", "❓ المساعدة")
    if WEBAPP_URL.startswith("https://"):
        web_button = types.KeyboardButton(
            text="🔗 تداول عبر محفظتي",
            web_app=types.WebAppInfo(url=WEBAPP_URL),
        )
        keyboard.row(web_button)
    return keyboard


def welcome(chat_id: int, user_id: int) -> None:
    store.ensure_user(user_id)
    bot.send_message(
        chat_id,
        "🚀 <b>TON Meme Trader</b>\n"
        "أداة متابعة عملات الميم على شبكة TON ومحاكاة التداول.\n\n"
        "ابدأ بالبحث عن رمز أو أرسل عنوان عقد Jetton.\n"
        "رصيد المحفظة التجريبية الابتدائي: <b>$1,000</b>.\n\n"
        "التداول الحقيقي يتم خارج البوت عبر محفظتك وتوقيعك.",
        reply_markup=main_keyboard(),
    )


@bot.message_handler(commands=["start", "menu"])
def start_handler(message: types.Message) -> None:
    welcome(message.chat.id, user_id_of(message))


@bot.message_handler(commands=["help"])
def help_handler(message: types.Message) -> None:
    bot.reply_to(message, help_text(), reply_markup=main_keyboard())


def help_text() -> str:
    return (
        "📚 <b>الأوامر</b>\n"
        "/search الاسم أو الرمز — البحث عن عملة على TON\n"
        "/token ADDRESS — تفاصيل عملة حسب عنوان العقد\n"
        "/watch ADDRESS — إضافة عملة للمراقبة\n"
        "/unwatch ADDRESS — حذفها من المراقبة\n"
        "/watchlist — عرض قائمة المراقبة\n"
        "/alert ADDRESS PERCENT — ضبط تنبيه نسبة التغير\n"
        "/paperbuy ADDRESS USD — شراء تجريبي بقيمة بالدولار\n"
        "/papersell ADDRESS USD — بيع تجريبي بقيمة حالية بالدولار\n"
        "/portfolio — رصيد ومحفظة تجريبية\n"
        "/trades — آخر الصفقات التجريبية\n\n"
        "مثال: <code>/paperbuy EQ... 25</code>\n"
        "كل عمليات paper لا تنفذ معاملات على البلوكشين."
    )


@bot.message_handler(commands=["search"])
def search_handler(message: types.Message) -> None:
    query = message.text.partition(" ")[2].strip()
    if len(query) < 2:
        bot.reply_to(message, "اكتب اسم العملة أو رمزها بعد الأمر. مثال: /search dogs")
        return
    try:
        results = market_api.search(query)
    except MarketDataError as exc:
        bot.reply_to(message, f"⚠️ {html_escape(str(exc))}")
        return
    if not results:
        bot.reply_to(message, "لم أجد أزواج TON مطابقة لهذا البحث.")
        return
    for market in results:
        bot.send_message(
            message.chat.id,
            market_text(market),
            reply_markup=token_keyboard(market, user_id_of(message)),
            disable_web_page_preview=True,
        )


@bot.message_handler(commands=["token", "price", "watch"])
def token_command_handler(message: types.Message) -> None:
    parts = message.text.split(maxsplit=1)
    if len(parts) < 2:
        bot.reply_to(message, "أرسل عنوان العقد بعد الأمر.")
        return
    address = parts[1].strip()
    try:
        market = market_api.token(address)
        if message.text.startswith("/watch"):
            store.watch(user_id_of(message), market)
            bot.reply_to(message, f"⭐ تمت إضافة {html_escape(market.symbol)} لقائمة المراقبة.")
        bot.send_message(
            message.chat.id,
            market_text(market),
            reply_markup=token_keyboard(market, user_id_of(message)),
            disable_web_page_preview=True,
        )
    except (MarketDataError, ValueError) as exc:
        bot.reply_to(message, f"⚠️ {html_escape(str(exc))}")


@bot.message_handler(commands=["unwatch"])
def unwatch_handler(message: types.Message) -> None:
    parts = message.text.split(maxsplit=1)
    if len(parts) < 2:
        bot.reply_to(message, "الاستخدام: /unwatch ADDRESS")
        return
    removed = store.unwatch(user_id_of(message), parts[1].strip())
    bot.reply_to(message, "تم الحذف من قائمة المراقبة." if removed else "العقد غير موجود في قائمتك.")


@bot.message_handler(commands=["watchlist"])
def watchlist_handler(message: types.Message) -> None:
    rows = store.watchlist(user_id_of(message))
    if not rows:
        bot.reply_to(message, "قائمة المراقبة فارغة. أضف عملة عبر /watch ADDRESS.")
        return
    lines = ["⭐ <b>قائمة المراقبة</b>"]
    for row in rows:
        lines.append(
            f"• <b>{html_escape(row['symbol'])}</b> — "
            f"<code>{html_escape(row['address'])}</code> "
            f"| تنبيه ±{row['alert_percent']}%"
        )
    bot.reply_to(message, "\n".join(lines), disable_web_page_preview=True)


@bot.message_handler(commands=["alert"])
def alert_handler(message: types.Message) -> None:
    parts = message.text.split()
    if len(parts) != 3:
        bot.reply_to(message, "الاستخدام: /alert ADDRESS PERCENT — مثال: /alert EQ... 12")
        return
    percent = to_decimal(parts[2])
    if percent <= 0 or percent > 1000:
        bot.reply_to(message, "النسبة يجب أن تكون أكبر من 0 وأقل من أو تساوي 1000.")
        return
    if store.set_alert(user_id_of(message), parts[1], percent):
        bot.reply_to(message, f"🔔 تم ضبط التنبيه عند تغير السعر ±{percent}% عن آخر قراءة.")
    else:
        bot.reply_to(message, "أضف العملة لقائمة المراقبة أولاً باستخدام /watch.")


@bot.message_handler(commands=["paperbuy", "papersell"])
def paper_trade_handler(message: types.Message) -> None:
    parts = message.text.split()
    if len(parts) != 3:
        bot.reply_to(message, "الاستخدام: /paperbuy ADDRESS USD أو /papersell ADDRESS USD")
        return
    address = parts[1].strip()
    amount = to_decimal(parts[2])
    if amount <= 0 or amount > Decimal("1000000000"):
        bot.reply_to(message, "أدخل قيمة موجبة بالدولار لا تتجاوز مليار.")
        return
    try:
        market = market_api.token(address)
        if message.text.startswith("/paperbuy"):
            quantity = store.paper_buy(user_id_of(message), market, amount)
            bot.reply_to(
                message,
                f"🧪 <b>شراء تجريبي ناجح</b>\n"
                f"العملة: {html_escape(market.symbol)}\n"
                f"القيمة: {money(amount)}\n"
                f"الكمية التقديرية: <code>{quantity:.10g}</code>\n"
                f"السعر المرجعي: {money(market.price_usd)}",
            )
        else:
            quantity, realized = store.paper_sell(user_id_of(message), market, amount)
            bot.reply_to(
                message,
                f"🧪 <b>بيع تجريبي ناجح</b>\n"
                f"العملة: {html_escape(market.symbol)}\n"
                f"القيمة: {money(amount)}\n"
                f"الكمية: <code>{quantity:.10g}</code>\n"
                f"الربح/الخسارة المحققة التقديرية: <b>{money(realized)}</b>",
            )
    except (MarketDataError, ValueError) as exc:
        bot.reply_to(message, f"⚠️ {html_escape(str(exc))}")


@bot.message_handler(commands=["portfolio"])
def portfolio_handler(message: types.Message) -> None:
    balance, holdings = store.portfolio(user_id_of(message))
    lines = ["🧪 <b>المحفظة التجريبية</b>", f"💵 الرصيد النقدي: <b>{money(balance)}</b>"]
    total_value = Decimal(0)
    for row in holdings:
        try:
            market = market_api.token(row["address"])
            quantity = Decimal(str(row["quantity"]))
            value = quantity * market.price_usd
            total_value += value
            lines.append(
                f"• {html_escape(row['symbol'])}: {quantity:.8g} "
                f"≈ <b>{money(value)}</b> | السعر {money(market.price_usd)}"
            )
        except (MarketDataError, InvalidOperation):
            lines.append(f"• {html_escape(row['symbol'])}: تعذر تحديث السعر حالياً.")
    lines.append(f"\n📊 قيمة الأصول المقدرة: <b>{money(total_value)}</b>")
    lines.append(f"💼 إجمالي القيمة: <b>{money(balance + total_value)}</b>")
    bot.reply_to(message, "\n".join(lines))


@bot.message_handler(commands=["trades"])
def trades_handler(message: types.Message) -> None:
    rows = store.recent_trades(user_id_of(message))
    if not rows:
        bot.reply_to(message, "لا توجد صفقات تجريبية بعد.")
        return
    lines = ["📜 <b>آخر الصفقات التجريبية</b>"]
    for row in rows:
        lines.append(
            f"{'🟢' if row['side'] == 'BUY' else '🔴'} {row['side']} "
            f"{html_escape(row['symbol'])} — {money(Decimal(row['amount_usd']))} "
            f"بسعر {money(Decimal(row['price_usd']))}"
        )
    bot.reply_to(message, "\n".join(lines))


@bot.callback_query_handler(func=lambda call: True)
def callback_handler(call: types.CallbackQuery) -> None:
    try:
        action, address = call.data.split(":", 1)
        if action == "watch":
            market = market_api.token(address)
            added = store.watch(call.from_user.id, market)
            bot.answer_callback_query(call.id, "أضيفت للمراقبة ⭐" if added else "العملة موجودة بالفعل.")
        elif action == "refresh":
            market = market_api.token(address)
            bot.answer_callback_query(call.id, "تم تحديث السعر.")
            bot.send_message(
                call.message.chat.id,
                market_text(market),
                reply_markup=token_keyboard(market, call.from_user.id),
                disable_web_page_preview=True,
            )
        elif action == "paperbuy":
            bot.answer_callback_query(call.id, "استخدم /paperbuy ADDRESS USD لتحديد قيمة الصفقة.")
            bot.send_message(
                call.message.chat.id,
                f"لشراء {html_escape(address)} تجريبياً، أرسل:\n"
                f"<code>/paperbuy {html_escape(address)} 25</code>"
            )
        else:
            bot.answer_callback_query(call.id, "إجراء غير معروف.")
    except Exception as exc:
        log.exception("Callback failed")
        bot.answer_callback_query(call.id, f"تعذر تنفيذ الإجراء: {str(exc)[:150]}", show_alert=True)


def alert_worker() -> None:
    while True:
        try:
            rows = store.watches()
            for row in rows:
                try:
                    market = market_api.token(row["address"])
                    old_price = to_decimal(row["last_price"])
                    new_price = market.price_usd
                    threshold = to_decimal(row["alert_percent"])
                    now = int(time.time())
                    last_alert = int(row["last_alert_at"])
                    if old_price > 0 and new_price > 0:
                        change = (new_price - old_price) / old_price * Decimal(100)
                        if abs(change) >= threshold and now - last_alert >= ALERT_COOLDOWN_SECONDS:
                            direction = "صعود" if change > 0 else "هبوط"
                            safe_send(
                                int(row["user_id"]),
                                f"🔔 <b>تنبيه سعر {html_escape(row['symbol'])}</b>\n"
                                f"حدث {direction} بنسبة <b>{change:+.2f}%</b>\n"
                                f"السعر الحالي: <b>{money(new_price)}</b>\n"
                                f"<code>{html_escape(row['address'])}</code>",
                                disable_web_page_preview=True,
                            )
                            store.update_price(int(row["user_id"]), row["address"], new_price, now)
                        else:
                            store.update_price(int(row["user_id"]), row["address"], new_price)
                    else:
                        store.update_price(int(row["user_id"]), row["address"], new_price)
                except MarketDataError as exc:
                    log.warning("Alert price fetch failed: %s", exc)
                time.sleep(0.25)
        except Exception:
            log.exception("Alert worker cycle failed")
        time.sleep(POLL_SECONDS)


@bot.message_handler(func=lambda message: True, content_types=["text"])
def text_router(message: types.Message) -> None:
    text = message.text.strip()
    if text == "❓ المساعدة":
        help_handler(message)
    elif text == "⭐ قائمة المراقبة":
        watchlist_handler(message)
    elif text == "🧪 المحفظة التجريبية":
        portfolio_handler(message)
    elif text == "📜 سجل الصفقات":
        trades_handler(message)
    elif text == "🔎 بحث عن عملة":
        bot.reply_to(message, "أرسل اسم العملة بعد الأمر:\n/search dogs")
    elif text == "📈 سعر عقد":
        bot.reply_to(message, "أرسل عنوان العقد بعد الأمر:\n/token ADDRESS")
    elif valid_address(text):
        token_command_handler_proxy(message, text)
    else:
        bot.reply_to(message, "لم أفهم الطلب. اضغط ❓ المساعدة لعرض الأوامر.")


def token_command_handler_proxy(message: types.Message, address: str) -> None:
    try:
        market = market_api.token(address)
        bot.send_message(
            message.chat.id,
            market_text(market),
            reply_markup=token_keyboard(market, user_id_of(message)),
            disable_web_page_preview=True,
        )
    except MarketDataError as exc:
        bot.reply_to(message, f"⚠️ {html_escape(str(exc))}")


def run() -> None:
    if not valid_bot_token(BOT_TOKEN):
        raise SystemExit("ضع توكن البوت في متغير البيئة BOT_TOKEN قبل التشغيل.")
    print(Fore.CYAN + Style.BRIGHT + r"""
  _______ ____  _   _   __  __ _____ __  __ _____
 |__   __/ __ \| \ | | |  \/  | ____|  \/  | ____|
    | | | |  | |  \| | | |\/| |  __| |\/| |  __|
    | | | |__| | |\  | | |  | | |___| |  | | |___
    |_|  \____/|_| \_| |_|  |_|_____|_|  |_|_____|
                 TON MEME TRADER
    """)
    threading.Thread(target=alert_worker, name="price-alerts", daemon=True).start()
    log.info("Bot started. Admin IDs configured: %s", len(ADMIN_IDS))
    bot.infinity_polling(skip_pending=True, timeout=30, long_polling_timeout=30)


if __name__ == "__main__":
    run()
