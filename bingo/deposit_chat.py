"""Private-chat deposit conversation, persisted across webhook/server restarts."""
import time
import uuid

from .engine import GameError
from .receipts import ReceiptError
from .wallet import Wallet
from .profiles import Profiles


def reply(update, settings, engine):
    update_id = update.get("update_id")
    sender = update.get("message", {}).get("from", {}) if isinstance(update.get("message"), dict) else {}
    uid = str(sender.get("id")) if isinstance(sender, dict) else ""
    chat = update.get("message", {}).get("chat", {}) if isinstance(update.get("message"), dict) else {}
    can_cache = (type(update_id) is int and isinstance(sender, dict) and type(sender.get("id")) is int and
                 isinstance(chat, dict) and type(chat.get("id")) is int and chat.get("id") == sender.get("id") and chat.get("type") == "private" and not sender.get("is_bot"))
    if can_cache:
        with engine._transaction() as db:
            cached = db.execute("SELECT reply FROM deposit_chat_replies WHERE update_id=? AND user_id=?", (update_id, uid)).fetchone()
            if cached:
                return {"chat_id": int(uid), "text": cached[0]}
    response = _reply(update, settings, engine)
    if response and can_cache:
        with engine._transaction() as db:
            db.execute("INSERT INTO deposit_chat_replies(update_id,user_id,reply,created) VALUES (?,?,?,?) ON CONFLICT (update_id) DO NOTHING",
                       (update_id, uid, response["text"], time.time()))
    return response


def _reply(update, settings, engine):
    message = update.get("message", {})
    if not isinstance(message, dict):
        return None
    chat, sender, text = message.get("chat", {}), message.get("from", {}), message.get("text")
    if (not isinstance(chat, dict) or not isinstance(sender, dict) or chat.get("type") != "private" or
            type(sender.get("id")) is not int or type(chat.get("id")) is not int or sender.get("id") != chat.get("id") or sender.get("is_bot") or not isinstance(text, str)):
        return None
    command = text.strip().split(maxsplit=1)[0].split("@")[0].lower() if text.strip() else ""
    if settings.funds_mode != "manual":
        return {"chat_id": chat["id"], "text": "Deposits are not enabled."} if command == "/deposit" else None
    uid, now = str(sender["id"]), time.time()
    am = Profiles(engine).chat_language(uid,"am" if str(sender.get("language_code","")).startswith("am") else "en")=="am"
    if command not in ("/deposit", "/canceldeposit", "/depositphone") and text.startswith("/"):
        return None
    wallet = Wallet(engine)
    if command in ("/deposit","/depositphone"):
        engine.register_user(uid, str(sender.get("first_name", "Player")))
        with engine._transaction() as db:
            instructions = wallet._instructions(db).strip()
            if not instructions:
                return {"chat_id": chat["id"], "text": "ገቢ መቀበል ለጊዜው አይቻልም። እባክዎ እርዳታ ያግኙ።" if am else "Deposits are currently unavailable. Please contact support."}
            db.execute("DELETE FROM registration_chats WHERE user_id=?", (uid,))
            db.execute("INSERT INTO deposit_chats(user_id,step,request_key,expires) VALUES (?,'message',?,?) "
                       "ON CONFLICT (user_id) DO UPDATE SET step='message',amount=NULL,sender_phone=NULL,request_key=excluded.request_key,expires=excluded.expires",
                       (uid, uuid.uuid4().hex, now + 1800))
        answer = (f"💵 በቴሌብር ገቢ ያድርጉ\n\n{instructions}\n\nወደዚህ ሂሳብ ያስተላልፉ፣ ከዚያም የዝውውር ቁጥሩን፣ የደረሰኝ አገናኙን ወይም የቴሌብር መልዕክቱን እዚህ ይላኩ።\n\nባለፉት 24 ሰዓታት የተደረገ ዝውውር ይጠቀሙ። 1 ክሬዲት = 1 ብር።" if am else
                  f"💵 Deposit with Telebirr\n\n{instructions}\n\nTransfer to this account, then send the transaction ID, receipt link or Telebirr confirmation message here.\n\nUse a transfer from the last 24 hours. 1 credit = 1 birr.")
        return {"chat_id": chat["id"], "text": answer}
    with engine._transaction() as db:
        state = db.execute("SELECT * FROM deposit_chats WHERE user_id=?", (uid,)).fetchone()
        if command == "/canceldeposit":
            db.execute("DELETE FROM deposit_chats WHERE user_id=?", (uid,))
            return {"chat_id": chat["id"], "text": "የገቢ ጥያቄው ተሰርዟል።" if am else "Deposit cancelled."}
    if not state:
        return None
    if state["expires"] < now:
        return {"chat_id": chat["id"], "text": "ጊዜው አልፏል። እንደገና /deposit ይላኩ።" if am else "This deposit session expired. Send /deposit to start again."}
    try:
        if state["step"] in ("amount","phone"):
            with engine._transaction() as db:
                db.execute("UPDATE deposit_chats SET step='message',amount=NULL,sender_phone=NULL WHERE user_id=? AND request_key=?", (uid, state["request_key"]))
            answer = "የዝውውር ቁጥሩን ወይም የቴሌብር ማረጋገጫ መልዕክቱን ይላኩ።" if am else "Send the transaction ID, receipt link or Telebirr confirmation message."
        elif state["step"] == "message":
            result = wallet.deposit_from_reference(uid, text, None, state["request_key"])
            with engine._transaction() as db:
                db.execute("UPDATE deposit_chats SET step='done' WHERE user_id=? AND request_key=?", (uid, state["request_key"]))
            from fractions import Fraction
            value = f"{float(Fraction(result['amount'])):.2f}"
            if result["status"]=="approved":
                balance=f"{float(Fraction(wallet.state(uid)['balance'])):.2f}"
                answer=(f"✅ {value} ክሬዲት ተጨምሯል።\n💰 ቀሪ ሂሳብ፦ {balance} ክሬዲት\n\nይጫወቱ ይጫኑና የመግቢያ መጠን ይምረጡ።" if am else f"✅ Deposit credited: {value} credits.\n💰 Available balance: {balance} credits.\n\nTap Play to choose your stake.")
            else:
                answer=(f"🕘 {value} ብር ገቢ ለግምገማ ተቀምጧል። ሁኔታውን በታሪክ → ዝውውሮች ይመልከቱ።" if am else f"🕘 Deposit saved: {value} birr. Awaiting review. Check History → Transfers for updates.")
        else:
            answer = "የገቢ ጥያቄዎ ተቀምጧል። ታሪክ ይክፈቱ፣ ወይም ለአዲስ ዝውውር /deposit ይላኩ።" if am else "Your deposit is already saved. Open History, or send /deposit for a new transfer."
    except (GameError, ReceiptError) as exc:
        messages={"invalid_message":("ትክክለኛ የዝውውር ቁጥር ወይም የቴሌብር መልዕክት ይላኩ።","Send a valid transaction ID or Telebirr confirmation message."),"duplicate_transfer":("ይህ ዝውውር አስቀድሞ ተልኳል። ሁኔታውን በታሪክ ይመልከቱ።","This transaction has already been submitted. Check History for its status."),"receipt_unavailable":("ደረሰኙን ማረጋገጥ አልተቻለም። እንደገና ይሞክሩ፣ ወይም በገንዘብ ቦርሳ → ገቢ የደረሰኝ ምስል ይላኩ።","The receipt is unavailable. Try again shortly, or upload a receipt in Wallet → Deposit.")}
        key=exc.code if isinstance(exc,GameError) else "invalid_message"
        answer=messages[key][0 if am else 1] if key in messages else ("ጥያቄዎን ያረጋግጡ ወይም እርዳታ ያግኙ።" if am else str(exc))
    return {"chat_id": chat["id"], "text": answer}
