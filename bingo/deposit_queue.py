"""Durable receipt jobs. No amount exists until the official receipt is read."""
import json
import re
import time
import uuid

from . import receipts
from .engine import GameError


class DepositQueue:
    def __init__(self, wallet):
        self.wallet = wallet

    @staticmethod
    def funding_sql(fields):
        return (f"(SELECT {fields} FROM money_requests UNION ALL SELECT id,user_id,'deposit',"
                "CASE WHEN status IN ('pending','checking','review') THEN 'pending' ELSE status END,"
                "NULL,reference,'Telebirr ' || sender_phone,created,reviewed,reviewer,note,NULL "
                "FROM deposit_jobs WHERE request_id IS NULL) funding")

    @staticmethod
    def pending_count(db, uid, exclude=""):
        return (db.execute("SELECT COUNT(*) FROM money_requests WHERE user_id=? AND status IN ('pending','processing')", (uid,)).fetchone()[0]
                + db.execute("SELECT COUNT(*) FROM deposit_jobs WHERE user_id=? AND request_id IS NULL "
                             "AND status IN ('pending','checking','review') AND id<>?", (uid, exclude)).fetchone()[0])

    @staticmethod
    def public(job):
        return {"id": job["id"], "user_id": job["user_id"], "kind": "deposit",
                "status": "rejected" if job["status"] == "rejected" else "pending", "amount": None,
                "reference": job["reference"], "account": "Telebirr " + job["sender_phone"],
                "created": job["created"], "reviewed": job["reviewed"], "reviewer": job["reviewer"],
                "note": job["note"], "payment_reference": None, "queued": True, "evidence_type": "message",
                "verification": {"pending": "queued", "checking": "checking"}.get(job["status"], "review"),
                "verification_reason": job["reason"]}

    def enqueue(self, uid, message, sender_phone, key):
        self.wallet._enabled()
        uid = str(uid)
        try:
            reference = receipts.message_reference(message)
            sender_phone = receipts.phone(sender_phone)
        except receipts.ReceiptError:
            raise GameError("Enter a transaction ID and the payment sender's full phone number.", "invalid_message") from None
        if not isinstance(key, str) or not re.fullmatch(r"[a-zA-Z0-9-]{16,64}", key):
            raise GameError("Invalid request key.")
        identity = f"{uid}:deposit:{key}"
        with self.wallet.engine._transaction() as db:
            if not db.execute("SELECT 1 FROM users WHERE id=?", (uid,)).fetchone():
                raise GameError("Open the app again to sign in.", "unauthorized")
            old = db.execute("SELECT * FROM money_requests WHERE idempotency_key=?", (identity,)).fetchone()
            if old:
                if old["reference"] != reference or old["account"] != "Telebirr " + sender_phone:
                    raise GameError("This request key has already been used for another request.")
                return self.wallet._public(old, db)
            job = db.execute("SELECT * FROM deposit_jobs WHERE idempotency_key=?", (identity,)).fetchone()
            if job:
                if job["reference"] != reference or job["sender_phone"] != sender_phone:
                    raise GameError("This request key has already been used for another request.")
                return self.public(job)
            if not self.wallet._instructions(db):
                raise GameError("The owner has not configured a receiving account yet.")
            if (db.execute("SELECT 1 FROM money_requests WHERE reference=?", (reference,)).fetchone()
                    or db.execute("SELECT 1 FROM deposit_jobs WHERE reference=?", (reference,)).fetchone()):
                raise GameError("This transfer reference has already been submitted.", "duplicate_transfer")
            if self.pending_count(db, uid) >= 5:
                raise GameError("Wait for your pending requests to be reviewed before submitting more.")
            request_id = "q_" + uuid.uuid4().hex
            db.execute("INSERT INTO deposit_jobs(id,user_id,reference,sender_phone,idempotency_key,created) VALUES (?,?,?,?,?,?)",
                       (request_id, uid, reference, sender_phone, identity, time.time()))
            return self.public(db.execute("SELECT * FROM deposit_jobs WHERE id=?", (request_id,)).fetchone())

    def get(self, uid, request_id):
        with self.wallet.engine._transaction() as db:
            job = db.execute("SELECT * FROM deposit_jobs WHERE id=? AND request_id IS NULL", (request_id,)).fetchone()
            if not job:
                row = db.execute("SELECT * FROM money_requests WHERE id=?", (request_id,)).fetchone()
                if row and self.wallet._can_check(db, uid, row):
                    return self.wallet._public(row, db)
            if not job or not self.wallet._can_check(db, uid, self.public(job)):
                raise GameError("Deposit request not found.", "forbidden")
            return self.public(job)

    def candidates(self, limit=10, request_id=None):
        with self.wallet.engine._transaction() as db:
            if self.wallet._verification_settings(db)["mode"] == "manual":
                return []
            where = "request_id IS NULL AND ((status='pending' AND next_attempt<=?) OR (status='checking' AND lease_until<=?))"
            values = [time.time(), time.time()]
            if request_id is not None:
                where += " AND id=?"
                values.append(request_id)
            values.append(limit)
            return [r[0] for r in db.execute("SELECT id FROM deposit_jobs WHERE " + where + " ORDER BY created,id LIMIT ?", values).fetchall()]

    def inspect(self, uid, request_id, lookup):
        self.wallet._owner(uid)
        with self.wallet.engine._transaction() as db:
            job = db.execute("SELECT * FROM deposit_jobs WHERE id=? AND request_id IS NULL", (request_id,)).fetchone()
            if not job:
                raise GameError("Deposit request not found.", "forbidden")
            rules = self.wallet._verification_settings(db)
        report, status, reason = {}, "verified", "bank_details_match"
        try:
            bank = lookup(job["reference"])
            amount = receipts.settled_amount(bank)
            report = {"source": receipts.receipt_url(job["reference"]), "receipt": bank}
            report.update(receipts.check_receipt(bank, job["reference"], amount, job["sender_phone"], rules, time.time()))
        except receipts.ReceiptError as error:
            status, reason = "review", str(error)
            if error.detail:
                report["failure"] = error.detail
        with self.wallet.engine._transaction() as db:
            current = db.execute("SELECT status FROM deposit_jobs WHERE id=?", (request_id,)).fetchone()
            unchanged = self.wallet._verification_settings(db) == rules
        return {"verification": status, "reason": reason, "bank_report": report, "read_only": True,
                "would_credit": status == "verified" and rules["mode"] == "automatic" and unchanged and current[0] in ("pending", "checking")}

    def process(self, uid, request_id, lookup):
        self.wallet._owner(uid)
        token, now = uuid.uuid4().hex, time.time()
        with self.wallet.engine._transaction() as db:
            job = db.execute("SELECT * FROM deposit_jobs WHERE id=? AND request_id IS NULL", (request_id,)).fetchone()
            rules = self.wallet._verification_settings(db)
            if not job:
                row = db.execute("SELECT * FROM money_requests WHERE id=?", (request_id,)).fetchone()
                return self.wallet._public(row, db) if row else None
            ready = ((job["status"] == "pending" and job["next_attempt"] <= now)
                     or (job["status"] == "checking" and (job["lease_until"] or 0) <= now))
            if not ready or rules["mode"] == "manual":
                return self.public(job)
            db.execute("UPDATE deposit_jobs SET status='checking',checked=?,attempts=attempts+1,lease_token=?,lease_until=? WHERE id=?",
                       (now, token, now + 300, request_id))
        try:
            bank = lookup(job["reference"])
            amount = receipts.settled_amount(bank)
            return self.wallet.create(job["user_id"], "deposit", amount, job["idempotency_key"].split(":", 2)[2],
                                      message=job["reference"], sender_phone=job["sender_phone"], _bank=bank,
                                      _job=(request_id, token, rules))
        except (receipts.ReceiptError, GameError) as error:
            reason = str(error) if isinstance(error, receipts.ReceiptError) else error.code
            if reason == "worker_lease_lost":
                return self.get(uid, request_id)
            detail = getattr(error, "detail", None)
            retry = (reason in ("lookup_unavailable", "settings_changed") and detail != "certificate_verification"
                     and time.time() - job["created"] < 86400)
            with self.wallet.engine._transaction() as db:
                current = db.execute("SELECT * FROM deposit_jobs WHERE id=?", (request_id,)).fetchone()
                if current["lease_token"] == token and current["status"] == "checking":
                    delay = min(900, 60 * 2 ** min(current["attempts"] - 1, 4))
                    db.execute("UPDATE deposit_jobs SET status=?,reason=?,report=?,next_attempt=?,lease_token=NULL,lease_until=NULL WHERE id=?",
                               ("pending" if retry else "review", reason, json.dumps({"failure": detail} if detail else {}),
                                time.time() + delay, request_id))
                    current = db.execute("SELECT * FROM deposit_jobs WHERE id=?", (request_id,)).fetchone()
                return self.public(current)

    def reject(self, uid, request_id, decision, note):
        with self.wallet.engine._transaction() as db:
            self.wallet._admin(db, uid)
            job = db.execute("SELECT * FROM deposit_jobs WHERE id=? AND request_id IS NULL", (request_id,)).fetchone()
            if not job:
                raise GameError("Request not found.")
            if decision != "reject":
                raise GameError("The receipt amount must be verified before this deposit can be approved.", "verification_required")
            if not note.strip():
                raise GameError("Give the player a reason for rejecting this request.")
            if job["status"] == "rejected":
                if str(uid) != self.wallet.settings.owner_telegram_id and str(uid) != job["reviewer"]:
                    raise GameError("Only the owner can view other administrators' completed reviews.", "forbidden")
                return self.public(job)
            db.execute("UPDATE deposit_jobs SET status='rejected',reviewed=?,reviewer=?,note=?,lease_token=NULL,lease_until=NULL WHERE id=?",
                       (time.time(), str(uid), note.strip(), request_id))
            return self.public(db.execute("SELECT * FROM deposit_jobs WHERE id=?", (request_id,)).fetchone())
