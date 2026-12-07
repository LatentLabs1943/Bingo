"""Player-provided registration details, separate from bank receipt evidence."""
import time

from .engine import GameError
from .receipts import phone, ReceiptError


class Profiles:
    def __init__(self, engine):
        self.engine = engine

    def state(self, uid):
        with self.engine._transaction() as db:
            row = db.execute("SELECT phone FROM user_profiles WHERE user_id=?", (str(uid),)).fetchone()
        return {"phone": row[0] if row else "", "registered": bool(row)}

    def save(self, uid, number):
        try:
            number = phone(number)
        except ReceiptError:
            raise GameError("Enter a full Ethiopian mobile number, for example 0912345678.", "invalid_phone") from None
        with self.engine._transaction() as db:
            db.execute("INSERT INTO user_profiles(user_id,phone,updated) VALUES (?,?,?) "
                       "ON CONFLICT (user_id) DO UPDATE SET phone=excluded.phone,updated=excluded.updated",
                       (str(uid), number, time.time()))
            db.execute("DELETE FROM registration_chats WHERE user_id=?", (str(uid),))
        return {"phone": number, "registered": True}

    def chat_language(self, uid, fallback="en"):
        with self.engine._transaction() as db:
            row=db.execute("SELECT language FROM chat_preferences WHERE user_id=?",(str(uid),)).fetchone()
        return row[0] if row and row[0] in ("am","en") else fallback

    def set_chat_language(self, uid, language):
        if language not in ("am","en"):
            raise GameError("Choose Amharic or English.")
        with self.engine._transaction() as db:
            db.execute("INSERT INTO chat_preferences(user_id,language) VALUES (?,?) ON CONFLICT (user_id) DO UPDATE SET language=excluded.language",(str(uid),language))


def chat_reply(update, engine):
    uid, update_id = str(update["message"]["from"]["id"]), update.get("update_id")
    if type(update_id) is int:
        with engine._transaction() as db:
            cached = db.execute("SELECT reply FROM deposit_chat_replies WHERE update_id=? AND user_id=?", (update_id, uid)).fetchone()
        if cached:
            return {"chat_id": int(uid), "text": cached[0]}
    response = _chat_reply(update, engine)
    if response and type(update_id) is int:
        with engine._transaction() as db:
            db.execute("INSERT INTO deposit_chat_replies(update_id,user_id,reply,created) VALUES (?,?,?,?) ON CONFLICT (update_id) DO NOTHING",
                       (update_id, uid, response["text"], time.time()))
    return response


def _chat_reply(update, engine):
    message = update["message"]
    sender, text = message["from"], message.get("text", "")
    uid, now = str(sender["id"]), time.time()
    command = text.strip().split(maxsplit=1)[0].split("@")[0].lower() if text.strip() else ""
    am = Profiles(engine).chat_language(uid,"am" if str(sender.get("language_code", "")).startswith("am") else "en")=="am"
    if command == "/register":
        engine.register_user(uid, str(sender.get("first_name") or "Player"))
        with engine._transaction() as db:
            db.execute("DELETE FROM deposit_chats WHERE user_id=?", (uid,))
            db.execute("INSERT INTO registration_chats(user_id,expires) VALUES (?,?) ON CONFLICT (user_id) DO UPDATE SET expires=excluded.expires",
                       (uid, now + 1800))
        return {"chat_id": int(uid), "text": "ለምዝገባ ሙሉ ስልክ ቁጥርዎን ይላኩ (09… ወይም 07…)።" if am else
                "📝 Save your contact number\n\nSend your full phone number (09… or 07…). You can also update it in Profile."}
    if command == "/cancelregistration":
        with engine._transaction() as db:
            db.execute("DELETE FROM registration_chats WHERE user_id=?", (uid,))
        return {"chat_id": int(uid), "text": "Registration cancelled. Your previously saved details are unchanged."}
    if command.startswith("/"):
        return None
    with engine._transaction() as db:
        active = db.execute("SELECT expires FROM registration_chats WHERE user_id=?", (uid,)).fetchone()
    if not active or active[0] < now:
        return None
    contact = message.get("contact")
    if isinstance(contact, dict):
        if contact.get("user_id") != sender["id"]:
            return {"chat_id": int(uid), "text": "Send your own contact or type your phone number."}
        text = contact.get("phone_number", "")
    try:
        saved = Profiles(engine).save(uid, text)
        answer = (f"✅ ምዝገባ ተጠናቋል። ስልክ፦ +{saved['phone']}" if am else
                  f"✅ Registration complete. Saved phone: +{saved['phone']}\n\nTap Play to choose a stake, or open Profile to manage your details.")
    except GameError as error:
        answer = str(error)
    return {"chat_id": int(uid), "text": answer}
