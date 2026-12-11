"""Telegram command launcher using the official Bot API (long polling)."""
import json
import logging
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from .config import Settings

logger = logging.getLogger("bingo.bot")


class TelegramError(Exception):
    pass


def telegram(token, method, data, timeout=40):
    request = Request(f"https://api.telegram.org/bot{token}/{method}",
                      data=json.dumps(data).encode(), headers={"Content-Type": "application/json"})
    try:
        with urlopen(request, timeout=timeout) as response:
            result = json.load(response)
    except HTTPError as exc:
        # HTTPError's URL contains the token. Never log the raw exception.
        raise TelegramError(f"Telegram returned HTTP {exc.code}") from None
    except (URLError, TimeoutError, OSError, ValueError):
        raise TelegramError("Telegram network request failed") from None
    if not result.get("ok"):
        raise TelegramError("Telegram rejected the bot request")
    return result["result"]


def reply_for(update, settings, engine=None):
    """Build native Telegram menu responses without sending messages."""
    from .telegram_menu import reply_for as native_reply
    return native_reply(update, settings, engine)


def acknowledge_callback(update, settings, *, send=None):
    """Dismiss Telegram's button spinner; stale callbacks must not block replies."""
    from .telegram_menu import callback_id
    send = send or telegram
    identifier = callback_id(update)
    if identifier:
        try:
            send(settings.bot_token, "answerCallbackQuery", {"callback_query_id": identifier}, timeout=4)
        except TelegramError:
            logger.warning("Could not acknowledge Telegram button; continuing with its reply.")


def configure_bot(settings):
    """Configure the same commands and menu in either deployment mode."""
    telegram(settings.bot_token, "setMyCommands", {"commands": [
        {"command": "start", "description": "Open Bingo / ቢንጎ ይጫወቱ"},
        {"command": "play", "description": "Choose your cards"},
        {"command": "register", "description": "Register your Telegram account"},
        {"command": "balance", "description": "Check your credit balance"},
        {"command": "wallet", "description": "Balance, deposits and withdrawals"},
        {"command": "history", "description": "Games and transfer history"},
        {"command": "profile", "description": "Your details and preferences"},
        {"command": "language", "description": "አማርኛ / English"},
        {"command": "cancel", "description": "Cancel the current conversation"},
        {"command": "menu", "description": "Show the button menu"},
        {"command": "support", "description": "Contact info"},
        {"command": "rules", "description": "Game rules / የጨዋታ ህጎች"},
        {"command": "help", "description": "How to play"},
    ] + ([{"command": "deposit", "description": "Deposit with a Telebirr transaction ID or message"},
          {"command": "withdraw", "description": "Open the withdrawal form"}] if settings.funds_mode == "manual" else [])})
    telegram(settings.bot_token, "setChatMenuButton", {"menu_button": {
        "type": "web_app", "text": "Play Edel Bingo", "web_app": {"url": settings.webapp_url}}})
    for code,description,short in (
        ("", "Welcome to Edel Bingo! Choose a stake, reserve up to two cartelas and play live Bingo. Add credits using a Telebirr transaction ID or confirmation message. Manage your balance, withdrawals and game history in the Mini App. Send /start to begin or /help for a quick guide.", "Edel Bingo: live games, Telebirr deposits, your wallet and game history — all inside Telegram."),
        ("am", "ወደ Edel Bingo እንኳን በደህና መጡ! የመግቢያ መጠን ይምረጡ፣ እስከ ሁለት ካርቴላዎች ይያዙና ቢንጎ ይጫወቱ። በቴሌብር የዝውውር ቁጥር ወይም መልዕክት ክሬዲት ይጨምሩ። ሂሳብዎን፣ ወጪዎንና ታሪክዎን በመተግበሪያው ይመልከቱ። ለመጀመር /start፣ ለመመሪያ /help ይላኩ።", "ቢንጎ፣ የቴሌብር ገቢ፣ የገንዘብ ቦርሳ እና የጨዋታ ታሪክ — በቴሌግራም።"),
    ):
        for language in (("", "en") if not code else (code,)):
            telegram(settings.bot_token,"setMyName",{"name":"Edel Bingo","language_code":language})
            telegram(settings.bot_token,"setMyDescription",{"description":description,"language_code":language})
            telegram(settings.bot_token,"setMyShortDescription",{"short_description":short,"language_code":language})


def run():
    settings = Settings.from_env()
    if not settings.bot_token:
        raise SystemExit("Set BOT_TOKEN in .env before starting the bot.")
    url = urlsplit(settings.webapp_url)
    if url.scheme != "https" or not url.netloc or url.username or url.password:
        raise SystemExit("Set WEBAPP_URL to the public HTTPS address of this app.")
    token = settings.bot_token
    if telegram(token, "getWebhookInfo", {}).get("url"):
        raise SystemExit("This bot has a webhook. Remove it before using the polling launcher.")
    configure_bot(settings)
    from .engine import Engine
    engine = Engine(settings)
    offset = 0
    logger.info("Bot launcher is listening. Funding mode: %s.", settings.funds_mode)
    while True:
        try:
            updates = telegram(token, "getUpdates", {"offset": offset, "timeout": 30,
                                                      "allowed_updates": ["message", "callback_query"]})
            for update in updates:
                acknowledge_callback(update, settings)
                reply = reply_for(update, settings, engine)
                if reply:
                    telegram(token, "sendMessage", reply)
                offset = update["update_id"] + 1
        except TelegramError as exc:
            logger.warning("%s; retrying in 3 seconds", exc)
            time.sleep(3)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        run()
    except KeyboardInterrupt:
        pass

