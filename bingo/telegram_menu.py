"""Telegram's native inline button menu and fixed button actions."""
from fractions import Fraction
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from .rules import rules_for
from .wallet import Wallet

CONTACT_URL = "https://t.me/Cbhapspie"
ACTIONS = {"b:register": "/register", "b:balance": "/balance", "b:deposit": "/deposit",
           "b:rules": "/rules", "b:menu": "/menu", "b:cancel": "/canceldeposit",
           "b:use_phone": "/depositphone", "b:cancel_register": "/cancelregistration"}


def callback_id(update):
    query = update.get("callback_query")
    value = query.get("id") if isinstance(query, dict) else None
    return value if isinstance(value, str) and 0 < len(value) <= 256 else None


def message_update(update):
    """A callback's user comes from query.from, never the bot's message.from."""
    if "callback_query" not in update:
        return update
    query = update["callback_query"]
    if not isinstance(query, dict) or not callback_id(update):
        return None
    command = ACTIONS.get(query.get("data")) if isinstance(query.get("data"), str) else None
    message = query.get("message")
    if not command or not isinstance(message, dict):
        return None
    return {"update_id": update.get("update_id"), "message": {
        "chat": message.get("chat"), "from": query.get("from"), "text": command}}


def app_url(settings, view):
    parts = urlsplit(settings.webapp_url)
    query = dict(parse_qsl(parts.query, keep_blank_values=True))
    query["view"] = view
    return urlunsplit(parts._replace(query=urlencode(query)))


def menu(settings, amharic=False):
    """Buttons are attached to the real Telegram message, as in the reference."""
    rows = [[{"text": "🎮 ይጫወቱ" if amharic else "🎮 Play", "web_app": {"url": settings.webapp_url}},
             {"text": "📝 ይመዝገቡ" if amharic else "📝 Register", "callback_data": "b:register"}]]
    balance = {"text": "💰 ቀሪ ሂሳብ" if amharic else "💰 Check Balance", "callback_data": "b:balance"}
    if settings.funds_mode == "manual":
        rows.append([balance, {"text": "💵 ገቢ" if amharic else "💵 Deposit", "callback_data": "b:deposit"}])
    else:
        rows.append([balance])
    rows.append([{"text": "☎️ የእውቂያ መረጃ" if amharic else "☎️ Contact Info", "url": CONTACT_URL},
                 {"text": "📖 መመሪያ" if amharic else "📖 Instructions", "callback_data": "b:rules"}])
    if settings.funds_mode == "manual":
        rows.append([{"text": "💸 ወጪ" if amharic else "💸 Withdraw", "web_app": {"url": app_url(settings, "withdrawal")}}])
    return {"inline_keyboard": rows}


def deposit_buttons(amharic=False, saved_phone=False):
    rows = [[
        {"text": "✖️ ሰርዝ" if amharic else "✖️ Cancel deposit", "callback_data": "b:cancel"},
        {"text": "🏠 ምናሌ" if amharic else "🏠 Menu", "callback_data": "b:menu"}]]
    if saved_phone:
        rows.insert(0, [{"text": "የተመዘገበውን ስልኬን ተጠቀም" if amharic else "Use my registered phone", "callback_data": "b:use_phone"}])
    return {"inline_keyboard": rows}


def credits(value):
    scaled = Fraction(value) * 100
    cents = scaled.numerator // scaled.denominator
    return f"{cents // 100:,}.{cents % 100:02d}"


def reply_for(update, settings, engine=None):
    routed = message_update(update)
    message = routed.get("message") if routed else None
    if not isinstance(message, dict):
        return None
    chat, sender, text = message.get("chat"), message.get("from"), message.get("text")
    if (not isinstance(chat, dict) or not isinstance(sender, dict) or chat.get("type") != "private" or
            type(chat.get("id")) is not int or type(sender.get("id")) is not int or
            chat["id"] <= 0 or chat["id"] != sender["id"] or sender.get("is_bot")):
        return None
    if text is None and isinstance(message.get("contact"), dict):
        text = ""
        message["text"] = text
    if not isinstance(text, str):
        return None
    parts = text.strip().split(maxsplit=1)
    command = parts[0].split("@")[0].lower() if parts else ""
    language = sender.get("language_code", "")
    am = isinstance(language, str) and language.startswith("am")
    uid = str(sender["id"])
    markup = menu(settings, am)
    if engine is not None and (command in ("/register", "/cancelregistration") or not command.startswith("/")):
        from .profiles import chat_reply, Profiles
        response = chat_reply(routed, engine)
        if response:
            with engine._transaction() as db:
                registration = db.execute("SELECT expires FROM registration_chats WHERE user_id=?", (uid,)).fetchone()
                draft = db.execute("SELECT step,expires FROM deposit_chats WHERE user_id=?", (uid,)).fetchone()
            import time
            if registration and registration[0] >= time.time():
                response["reply_markup"] = {"inline_keyboard": [[{"text": "Cancel registration", "callback_data": "b:cancel_register"}]]}
            elif draft and draft["step"] != "done" and draft["expires"] >= time.time():
                response["reply_markup"] = deposit_buttons(am, draft["step"] == "phone" and Profiles(engine).state(uid)["registered"])
            else:
                response["reply_markup"] = markup
            return response
    # Buttons become slash commands before the existing durable deposit flow.
    # Navigation must never be interpreted as an amount, phone, or receipt.
    if command not in ("/start", "/menu", "/play", "/register", "/balance", "/withdraw", "/rules", "/help", "/support"):
        if engine is None:
            return None
        from .deposit_chat import reply
        response = reply(routed, settings, engine)
        if response:
            with engine._transaction() as db:
                row = db.execute("SELECT step,expires FROM deposit_chats WHERE user_id=?", (uid,)).fetchone()
            import time
            active = row and row["step"] != "done" and row["expires"] >= time.time()
            from .profiles import Profiles
            response["reply_markup"] = deposit_buttons(am, row["step"] == "phone" and Profiles(engine).state(uid)["registered"]) if active else markup
        return response
    if engine is not None:
        engine.register_user(uid, str(sender.get("first_name") or "Player"))
    if command == "/balance":
        if engine is None:
            return None
        if settings.funds_mode == "manual":
            state = Wallet(engine).state(uid)
            answer = (f"💰 ቀሪ ሂሳብ: {credits(state['balance'])} ክሬዲት\nለወጪ የተያዘ: {credits(state['held'])} ክሬዲት\n\n1 ክሬዲት = 1 ብር።"
                      if am else f"💰 Your balance: {credits(state['balance'])} credits\nHeld for withdrawal: {credits(state['held'])} credits\n\n1 credit = 1 birr.")
        else:
            with engine._transaction() as db:
                value = db.execute("SELECT balance FROM users WHERE id=?", (uid,)).fetchone()[0]
            answer = f"💰 {credits(value)} " + ("የሙከራ ክሬዲት" if am else "practice credits")
    elif command == "/register":
        answer = ("✅ ተመዝግበዋል። ይጫወቱ በሚለው ወደ ጨዋታው ይግቡ።" if am else
                  "✅ You’re registered! Tap Play to open the room. You need enough credits for each cartela you reserve.")
    elif command == "/withdraw":
        answer = ("💸 የወጪ ቅጹን ለመክፈት ወጪ የሚለውን ይጫኑ።" if am else
                  "💸 Tap Withdraw below to choose an amount and check your verified payout account.") if settings.funds_mode == "manual" else "Withdrawals are not enabled in practice mode."
    elif command in ("/rules", "/help"):
        answer = rules_for(settings, "am" if am else "en")
    elif command == "/support":
        answer = "☎️ Contact Info: @Cbhapspie\n" + CONTACT_URL
    else:
        answer = ("🎱 ወደ Lucky Bingo እንኳን በደህና መጡ!\n\nከታች ካሉት አማራጮች ይምረጡ።" if am else
                  "🎱 Welcome to Lucky Bingo!\n\nChoose an option below.")
        answer += "\n\n" + (("1 ክሬዲት = 1 ብር።" if am else "1 credit = 1 birr.") if settings.funds_mode == "manual" else
                                  ("የሙከራ ክሬዲት ብቻ።" if am else "Practice credits only · No cash prizes."))
    return {"chat_id": chat["id"], "text": answer, "reply_markup": markup}
