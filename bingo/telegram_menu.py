"""Telegram's native inline button menu and fixed button actions."""
from fractions import Fraction
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from .rules import rules_for
from .wallet import Wallet

CONTACT_URL = "https://t.me/Cbhapspie"
ACTIONS = {"b:register": "/register", "b:balance": "/balance", "b:deposit": "/deposit",
           "b:rules": "/rules", "b:menu": "/menu", "b:cancel": "/canceldeposit",
           "b:use_phone": "/deposit", "b:cancel_register": "/cancelregistration",
           "b:help":"/help", "b:en":"/language_en", "b:am":"/language_am"}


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
    if view in ("game","wallet","profile","history"):
        query.pop("view",None)
        return urlunsplit(parts._replace(query=urlencode(query),fragment=view))
    query["view"] = view
    return urlunsplit(parts._replace(query=urlencode(query),fragment="history" if view=="transfers" else "wallet"))


def menu(settings, amharic=False):
    """Buttons are attached to the real Telegram message, as in the reference."""
    rows = [[{"text": "🎮 ይጫወቱ" if amharic else "🎮 Play", "web_app": {"url": app_url(settings,"game")}},
             {"text": "👛 የገንዘብ ቦርሳ" if amharic else "👛 Wallet", "web_app": {"url": app_url(settings,"wallet")}}]]
    balance = {"text": "💰 ቀሪ ሂሳብ" if amharic else "💰 Check Balance", "callback_data": "b:balance"}
    if settings.funds_mode == "manual":
        rows.append([{"text": "💵 ገቢ" if amharic else "💵 Deposit", "callback_data": "b:deposit"},
                     {"text": "💸 ወጪ" if amharic else "💸 Withdraw", "web_app": {"url": app_url(settings,"withdrawal")}}])
    rows.extend([[{"text":"🕘 ታሪክ" if amharic else "🕘 History","web_app":{"url":app_url(settings,"history")}},
                  {"text":"👤 የግል መረጃ" if amharic else "👤 Profile","web_app":{"url":app_url(settings,"profile")}}],
                 [balance,{"text":"📖 እንዴት መጫወት ይቻላል?" if amharic else "📖 How to play","callback_data":"b:help"}],
                 [{"text":"📝 ይመዝገቡ" if amharic else "📝 Register","callback_data":"b:register"},
                  {"text":"☎️ እርዳታ" if amharic else "☎️ Support","url":CONTACT_URL}],
                 [{"text":"አማርኛ"+(" ✓" if amharic else ""),"callback_data":"b:am"},
                  {"text":"English"+(" ✓" if not amharic else ""),"callback_data":"b:en"}]])
    return {"inline_keyboard": rows}


def deposit_buttons(amharic=False, saved_phone=False):
    rows = [[
        {"text": "✖️ ሰርዝ" if amharic else "✖️ Cancel deposit", "callback_data": "b:cancel"},
        {"text": "🏠 ምናሌ" if amharic else "🏠 Menu", "callback_data": "b:menu"}]]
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
    if text is None and (message.get("photo") or message.get("document")):
        am=str(sender.get("language_code","")).startswith("am")
        if engine is not None:
            from .profiles import Profiles
            am=Profiles(engine).chat_language(str(sender["id"]),"am" if am else "en")=="am"
        return {"chat_id":chat["id"],"text":"ደረሰኝ ለመላክ የገንዘብ ቦርሳ → ገቢ ይክፈቱ።" if am else "To upload a receipt, open Wallet → Deposit → Upload a receipt.","reply_markup":menu(settings,am)}
    if not isinstance(text, str):
        return None
    parts = text.strip().split(maxsplit=1)
    command = parts[0].split("@")[0].lower() if parts else ""
    language = sender.get("language_code", "")
    am = isinstance(language, str) and language.startswith("am")
    uid = str(sender["id"])
    if engine is not None:
        from .profiles import Profiles
        if command in ("/language_am","/language_en"):
            engine.register_user(uid,str(sender.get("first_name") or "Player"))
            Profiles(engine).set_chat_language(uid,command.rsplit("_",1)[1])
        am=Profiles(engine).chat_language(uid,"am" if am else "en")=="am"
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
                response["reply_markup"] = {"inline_keyboard": [[{"text": "ምዝገባ ሰርዝ" if am else "Cancel registration", "callback_data": "b:cancel_register"}]]}
            elif draft and draft["step"] != "done" and draft["expires"] >= time.time():
                response["reply_markup"] = deposit_buttons(am, draft["step"] == "phone" and Profiles(engine).state(uid)["registered"])
            else:
                response["reply_markup"] = markup
            return response
    # Buttons become slash commands before the existing durable deposit flow.
    # Navigation must never be interpreted as an amount, phone, or receipt.
    if command=="/cancel":
        if engine is not None:
            with engine._transaction() as db:
                db.execute("DELETE FROM deposit_chats WHERE user_id=?",(uid,))
                db.execute("DELETE FROM registration_chats WHERE user_id=?",(uid,))
        return {"chat_id":chat["id"],"text":"ተሰርዟል። ከምናሌው ይምረጡ።" if am else "Cancelled. Choose an option below.","reply_markup":markup}
    if command not in ("/start", "/menu", "/play", "/register", "/balance", "/withdraw", "/rules", "/help", "/support", "/wallet", "/profile", "/history", "/language", "/language_am", "/language_en"):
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
        return response or {"chat_id":chat["id"],"text":"ከታች ካሉት አማራጮች ይምረጡ፣ ወይም /help ይላኩ።" if am else "Choose an option below, or send /help to get started.","reply_markup":markup}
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
                  "💸 Tap Withdraw below to enter an amount and the account where you want to receive it.") if settings.funds_mode == "manual" else "Withdrawals are not enabled in practice mode."
    elif command == "/rules":
        answer = rules_for(settings, "am" if am else "en")
    elif command=="/help":
        answer=("🎱 እንዴት መጫወት ይቻላል?\n\n1. ክሬዲት ለመጨመር ገቢ ይምረጡ።\n2. ይጫወቱ ይጫኑና የመግቢያ መጠን ይምረጡ።\n3. እስከ 2 ካርቴላዎች ይምረጡ።\n4. በራስ ሰር ማጥቆር በነባሪ ይበራል።\n5. መስመር፣ አግዳሚ ወይም አራት ማዕዘናት ያሟሉና ያሸንፉ!\n\nሂሳብዎን በገንዘብ ቦርሳ፣ ጨዋታዎችንና ዝውውሮችን በታሪክ ይመልከቱ። /rules ሙሉ ህጎቹን ያሳያል።" if am else
                "🎱 How to play\n\n1. Tap Deposit to add credits.\n2. Tap Play and choose your stake.\n3. Reserve up to 2 cartelas.\n4. Automatic marking is on by default.\n5. Complete a row, column, diagonal or four corners to win.\n\nUse Wallet for deposits and withdrawals, History for your games and transfers, and Profile for your preferences. Send /rules for the full rules.")
    elif command in ("/wallet","/profile","/history","/play"):
        answer={"/wallet":("👛 ሂሳብዎን ለማየት የገንዘብ ቦርሳ ይክፈቱ።","👛 Open Wallet below to see your balance, deposit or withdraw."),"/profile":("👤 መረጃዎንና ምርጫዎችዎን በግል መረጃ ያስተካክሉ።","👤 Open Profile below to manage your details and preferences."),"/history":("🕘 ጨዋታዎችዎንና ዝውውሮችዎን በታሪክ ይመልከቱ።","🕘 Open History below to see your games, deposits and withdrawals."),"/play":("🎮 ይጫወቱ ይጫኑ፣ መጠን ይምረጡና ካርቴላዎችዎን ይያዙ።","🎮 Tap Play, choose a stake and reserve your cartelas.")}[command][0 if am else 1]
    elif command.startswith("/language"):
        answer="ቋንቋ፦ አማርኛ። ለመቀየር ከታች ይምረጡ።" if am else "Language: English. Choose a language below."
    elif command == "/support":
        answer = ("☎️ እርዳታ፦ @Cbhapspie\nስለ ገቢ ሲጠይቁ የዝውውር ቁጥሩን ይጨምሩ።\n" if am else "☎️ Support: @Cbhapspie\nInclude your transaction ID when asking about a deposit.\n") + CONTACT_URL
    else:
        answer = (("🏠 ዋና ምናሌ\n\nከታች ይምረጡ።" if am else "🏠 Main menu\n\nChoose an option below.") if command=="/menu" else
                  ("🎱 ወደ Lucky Bingo እንኳን በደህና መጡ!\n\nየመግቢያ መጠን ይምረጡ፣ እስከ 2 ካርቴላዎች ይያዙና ይጫወቱ። ቁጥሮችዎ በነባሪ በራስ ሰር ይጠቆራሉ።\n\nክሬዲት ለመጨመር ገቢ፣ ለመጫወት ይጫወቱ ይምረጡ። እርዳታ ከፈለጉ /help ይላኩ።" if am else
                  "🎱 Welcome to Lucky Bingo!\n\nChoose a stake, reserve up to 2 cartelas and play. Your called numbers are marked automatically by default.\n\nTap Deposit to add credits or Play to choose a game. Your Wallet, History and Profile are always one tap away. Need a hand? Send /help."))
        answer += "\n\n" + (("1 ክሬዲት = 1 ብር።" if am else "1 credit = 1 birr.") if settings.funds_mode == "manual" else
                                  ("የሙከራ ክሬዲት ብቻ።" if am else "Practice credits only · No cash prizes."))
    return {"chat_id": chat["id"], "text": answer, "reply_markup": markup}
