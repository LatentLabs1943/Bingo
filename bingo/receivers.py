"""Receiving account settings and durable rotation inside the wallet transaction."""
import json
import secrets

from . import receipts
from .engine import GameError

MAX_ACCOUNTS = 20


def accounts(rules):
    primary = {key: rules.get(key, "") for key in ("recipient_phone", "recipient_name")}
    return ([primary] if primary["recipient_phone"] and primary["recipient_name"] else []) + rules.get("accounts", [])


def validate(value):
    required = {"mode", "recipient_phone", "recipient_name"}
    if (not isinstance(value, dict) or not required <= value.keys() or
            value.keys() - required - {"accounts", "rotate_every"} or
            value["mode"] not in ("manual", "check", "automatic")):
        raise GameError("Invalid receipt verification settings.")
    result = dict(value)
    extra = result.get("accounts", [])
    interval = result.get("rotate_every", 10)
    if not isinstance(extra, list) or len(extra) >= MAX_ACCOUNTS:
        raise GameError(f"Use at most {MAX_ACCOUNTS} receiving accounts.")
    if type(interval) is not int or not 1 <= interval <= 100000:
        raise GameError("Rotate after 1 to 100,000 approved deposits.")
    normalized = []
    for index, account in enumerate([value] + extra):
        if index and (not isinstance(account, dict) or set(account) != {"recipient_phone", "recipient_name"}):
            raise GameError("Each receiving number needs its account-holder name.")
        number, name = account.get("recipient_phone"), account.get("recipient_name")
        if not isinstance(number, str) or not isinstance(name, str) or len(name) > 120:
            raise GameError("Invalid receiving account details.")
        try:
            number = receipts.phone(number) if number else ""
        except receipts.ReceiptError:
            raise GameError("Enter the full receiving Telebirr phone number.") from None
        name = name.strip()
        if index and (not number or not receipts.account_name(name)):
            raise GameError("Each receiving number needs its account-holder name.")
        normalized.append({"recipient_phone": number, "recipient_name": name})
    result.update(normalized[0])
    if "accounts" in result:
        result["accounts"] = normalized[1:]
    pool = accounts(result)
    if result["mode"] != "manual" and not pool:
        raise GameError("Configure a full receiving Telebirr number and exact receiving name before enabling checks.")
    phones, matches = set(), set()
    for account in pool:
        number = account["recipient_phone"]
        match = (receipts.account_name(account["recipient_name"]), number[-4:])
        if number in phones or match in matches:
            raise GameError("Receiving accounts must have distinct numbers and name/last-four combinations.")
        phones.add(number)
        matches.add(match)
    return result


def status(db, rules):
    pool = accounts(rules)
    saved = db.execute("SELECT value FROM metadata WHERE key='receiver_rotation'").fetchone()
    state = json.loads(saved[0]) if saved else {}
    active = next((a for a in pool if a["recipient_phone"] == state.get("phone")), pool[0] if pool else None)
    completed = state.get("completed", 0) if active and active["recipient_phone"] == state.get("phone") else 0
    return {"account": active, "completed": completed, "rotate_every": rules.get("rotate_every", 10),
            "account_count": len(pool)}


def save_state(db, phone, completed):
    db.execute("INSERT INTO metadata(key,value) VALUES ('receiver_rotation',?) ON CONFLICT (key) DO UPDATE SET value=excluded.value",
               (json.dumps({"phone": phone, "completed": completed}),))


def configure(db, old, new):
    current = status(db, new)
    completed = current["completed"] if old.get("rotate_every", 10) == new.get("rotate_every", 10) else 0
    save_state(db, current["account"]["recipient_phone"] if current["account"] else "", completed)


def approved(db, rules):
    """Called only beside the first deposit credit, under the shared DB lock."""
    pool = accounts(rules)
    if len(pool) < 2:
        return
    current = status(db, rules)
    number, completed = current["account"]["recipient_phone"], current["completed"] + 1
    if completed >= current["rotate_every"]:
        number = secrets.choice([a["recipient_phone"] for a in pool if a["recipient_phone"] != number])
        completed = 0
    save_state(db, number, completed)


def check(bank, reference, amount, sender_phone, rules, now):
    # Rotation changes only the displayed destination, not the accepted pool.
    # Payments to another configured number remain valid after the display moves.
    for account in accounts(rules):
        try:
            return receipts.check_receipt(bank, reference, amount, sender_phone, account, now)
        except receipts.ReceiptError as error:
            if str(error) != "recipient_mismatch":
                raise
    if not accounts(rules):
        return receipts.check_receipt(bank, reference, amount, sender_phone, rules, now)
    raise receipts.ReceiptError("recipient_mismatch")
