"""Private-chat deposit conversation, persisted across webhook/server restarts."""
import time
import uuid

from .engine import GameError
from .receipts import ReceiptError, phone, message_reference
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
    if command not in ("/deposit", "/canceldeposit", "/depositphone") and text.startswith("/"):
        return None
    wallet = Wallet(engine)
    if command == "/deposit":
        engine.register_user(uid, str(sender.get("first_name", "Player")))
        with engine._transaction() as db:
            if not wallet._instructions(db).strip():
                return {"chat_id": chat["id"], "text": "The owner has not configured a receiving account yet."}
            db.execute("DELETE FROM registration_chats WHERE user_id=?", (uid,))
            test = wallet._receipt_test_payer(db, uid)
            if test:
                db.execute("INSERT INTO deposit_chats(user_id,step,amount,sender_phone,request_key,expires) VALUES (?,'test_message',?,?,?,?) "
                           "ON CONFLICT (user_id) DO UPDATE SET step='test_message',amount=excluded.amount,sender_phone=excluded.sender_phone,request_key=excluded.request_key,expires=excluded.expires",
                           (uid, test["reference"], test["sender_phone"], uuid.uuid4().hex, min(now + 1800, test["expires"])))
                return {"chat_id": chat["id"], "text": f"Temporary receipt test: send {test['reference']}. The payer phone saved with the original deposit will be used; you do not need to enter it. This exception is for this receipt only and can credit once."}
            db.execute("INSERT INTO deposit_chats(user_id,step,request_key,expires) VALUES (?,'phone',?,?) "
                       "ON CONFLICT (user_id) DO UPDATE SET step='phone',amount=NULL,sender_phone=NULL,request_key=excluded.request_key,expires=excluded.expires",
                       (uid, uuid.uuid4().hex, now + 1800))
        saved = Profiles(engine).state(uid)["phone"]
        answer = "Enter the payment sender's full Telebirr phone number (09… or 07…). The payer can be someone else. The deposit amount comes from the official receipt."
        if saved:
            answer += f"\n\nYour registered phone: +{saved}. Use the button below to confirm it, or enter another payer's number."
        return {"chat_id": chat["id"], "text": answer}
    with engine._transaction() as db:
        state = db.execute("SELECT * FROM deposit_chats WHERE user_id=?", (uid,)).fetchone()
        if command == "/canceldeposit":
            db.execute("DELETE FROM deposit_chats WHERE user_id=?", (uid,))
            return {"chat_id": chat["id"], "text": "Deposit conversation cancelled. Existing submitted requests are unchanged."}
    if not state:
        return None
    if state["expires"] < now:
        return {"chat_id": chat["id"], "text": "The deposit conversation expired. Start again with /deposit."}
    try:
        if state["step"] == "amount":
            with engine._transaction() as db:
                db.execute("UPDATE deposit_chats SET step='phone',amount=NULL WHERE user_id=? AND request_key=?", (uid, state["request_key"]))
            answer = "The amount is now read from the bank receipt. Enter the payment sender's full Telebirr phone number."
        elif state["step"] == "phone":
            number = phone(Profiles(engine).state(uid)["phone"] if command == "/depositphone" else text.strip())
            with engine._transaction() as db:
                db.execute("UPDATE deposit_chats SET step='message',sender_phone=? WHERE user_id=? AND request_key=? AND step='phone'", (number, uid, state["request_key"]))
                instructions = wallet._instructions(db)
            answer = f"Transfer using these receiving details:\n\n{instructions}\n\nThen send the transaction ID, receipt link, or confirmation message. Only the ID is extracted from your message. The amount, names, masked phone numbers, date and status come from the official receipt. Service fees are not credited."
        elif state["step"] in ("message", "test_message"):
            if state["step"] == "test_message" and message_reference(text) != state["amount"]:
                raise GameError(f"This test is only for {state['amount']}. Use /canceldeposit to leave the test.")
            result = wallet.deposit_from_reference(uid, text, state["sender_phone"], state["request_key"])
            with engine._transaction() as db:
                db.execute("UPDATE deposit_chats SET step='done' WHERE user_id=? AND request_key=?", (uid, state["request_key"]))
            from fractions import Fraction
            value = f"{float(Fraction(result['amount'])):.2f}"
            answer = f"Deposit credited: {value} credits. Open Bingo to see your balance." if result["status"] == "approved" else f"Deposit saved for verification/admin review: {value} birr from the receipt. Open Deposit in Bingo to see its status."
        else:
            answer = "Your deposit request is already saved. Check Deposit in Bingo, or use /deposit for a new transfer."
    except (GameError, ReceiptError) as exc:
        answer = str(exc) if isinstance(exc, GameError) else "Enter a full Ethiopian mobile number, for example 0912345678."
    return {"chat_id": chat["id"], "text": answer}
