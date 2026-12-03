from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime
from fractions import Fraction
from email.message import Message
import io
import json
from pathlib import Path
import tempfile
import threading
import time
import ssl
import unittest
from unittest.mock import patch
from urllib.error import URLError

from fastapi.testclient import TestClient

from bingo import receipts
from bingo.bot import reply_for
from bingo.config import Settings
from bingo.engine import Engine, GameError
from bingo.server import create_app
from bingo.wallet import Wallet
from tests.test_api import TOKEN, signed_data

# Entirely synthetic: never store a player's actual SMS, reference or balance.
REFERENCE = "TESTA12345"
SENDER = "251911111111"
RECEIVER = "251922222222"


def sms(reference=REFERENCE):
    return ("Dear Sample Payer You have transferred ETB 250.00 to SAMPLE RECEIVER (2519****2222) "
            "on 30/11/2026 12:16:26. Your transaction number is " + reference + ". The service fee is ETB 1.74 "
            "and 15% VAT on the service fee is ETB 0.26. Your current E-Money Account balance is ETB 999.99. "
            "To download your payment information please click this link: https://transactioninfo.ethiotelecom.et/receipt/" + reference +
            ". Thank you for using telebirr Ethio telecom")


def bank_fields(reference=REFERENCE):
    return {"reference": reference, "status": "Completed", "payer_phone": SENDER, "payer_name": "Sample Payer",
            "receiver_phone": RECEIVER, "receiver_name": "Sample Receiver", "amount": "250.00 Birr",
            "date": datetime.now(receipts.EAT).strftime("%d-%m-%Y %H:%M:%S")}


def bank_html(reference=REFERENCE):
    fields = bank_fields(reference)
    return "<html><table>" + "".join(f"<tr><td>{label}</td><td>{fields[key]}</td></tr>" for label, key in (
        ("Payer Name", "payer_name"),
        ("የከፋይ ቴሌብር ቁ./Payer telebirr no.", "payer_phone"),
        ("Credited party account no", "receiver_phone"), ("Credited Party name", "receiver_name"),
        ("Transaction Status", "status"))) + (
        "<tr><th>Receipt No.</th><th>Payment Date</th><th>Settled Amount</th><th>Service Fee</th></tr>"
        f"<tr><td>{reference}</td><td>{fields['date']}</td><td>250.00 Birr</td><td>1.74 Birr</td></tr></table></html>")


class ReceiptParserTests(unittest.TestCase):
    def test_confirmation_format_and_conflicting_references(self):
        self.assertEqual(receipts.message_reference(sms()), REFERENCE)
        for value in (sms().replace("number is TESTA12345", "number is TESTB12345"),
                      "https://localhost/receipt/TESTA12345", "https://transactioninfo.ethiotelecom.et.evil.test/receipt/TESTA12345"):
            with self.assertRaises(receipts.ReceiptError):
                receipts.message_reference(value)
        with self.assertRaises(receipts.ReceiptError):
            receipts.receipt_url("http://127.0.0.1/")

    def test_table_labels_and_header_row_select_settled_amount_not_fee(self):
        fields = receipts.parse_receipt(bank_html())
        self.assertEqual(fields["amount"], "250.00 Birr")
        result = receipts.check_receipt(fields, REFERENCE, "250", SENDER,
                                        {"recipient_phone": RECEIVER, "recipient_name": "Sample Receiver"}, time.time())
        self.assertEqual(result["amount"], "250")
        live_layout = bank_html().replace("<tr><td>Transaction Status</td><td>Completed</td></tr>", "<tr><td>Completed</td></tr>").replace("Receipt No.", "Invoice No.")
        self.assertEqual(receipts.parse_receipt(live_layout)["reference"], REFERENCE)
        with self.assertRaises(receipts.ReceiptError):
            receipts.parse_receipt(bank_html() + "<table><tr><td>Settled Amount</td><td>500 Birr</td></tr></table>")

    def test_mismatches_old_dates_and_unsuccessful_records_fail_closed(self):
        for update in ({"amount":"251.74 Birr"}, {"amount":"250 USD"}, {"payer_phone":"2519****9999"},
                       {"receiver_phone":"2519****9999"}, {"receiver_phone":SENDER}, {"status":"Pending"},
                       {"date":"01-01-2020 00:00:00"}, {"reference":"DIFFERENT1"}, {"receiver_name":"Someone else"}):
            with self.subTest(update=update), self.assertRaises(receipts.ReceiptError):
                receipts.check_receipt({**bank_fields(), **update}, REFERENCE, "250", SENDER,
                                       {"recipient_phone":RECEIVER,"recipient_name":"Sample Receiver"}, time.time())

    def test_receiver_name_and_last_four_match_without_comparing_masked_prefix(self):
        recipient = {"recipient_phone":RECEIVER,"recipient_name":"Sample Receiver"}
        for displayed in ("2519****2222", "09****2222", "+251 9xxxx 2222", "2517****2222", "25191***2222"):
            with self.subTest(displayed=displayed):
                report = receipts.check_receipt({**bank_fields(),"receiver_phone":displayed,"receiver_name":"  SAMPLE   RECEIVER  "},
                                                REFERENCE, "250", SENDER, recipient, time.time())
                self.assertEqual(report["receiver_match"], "name_and_last_four")
        for displayed in ("2519****3333", "2519*****222", "251933332222", "2222", "********2222", "2519????2222"):
            with self.subTest(displayed=displayed), self.assertRaises(receipts.ReceiptError):
                receipts.check_receipt({**bank_fields(),"receiver_phone":displayed}, REFERENCE, "250", SENDER, recipient, time.time())
        for receiver_name in ("", "Someone Else", "Sample Receivеr"):
            # Last example contains a Cyrillic letter, not an exact name match.
            with self.subTest(receiver_name=receiver_name), self.assertRaises(receipts.ReceiptError):
                receipts.check_receipt({**bank_fields(),"receiver_phone":"2519****2222","receiver_name":receiver_name},
                                       REFERENCE,"250",SENDER,recipient,time.time())
        with self.assertRaisesRegex(receipts.ReceiptError, "receiver_name_required"):
            receipts.check_receipt(bank_fields(), REFERENCE,"250",SENDER,{**recipient,"recipient_name":""},time.time())

    def test_http_transport_is_fixed_https_bounded_and_errors_are_sanitized(self):
        class Response(io.BytesIO):
            status = 200
            headers = Message()
        Response.headers["Content-Type"] = "text/html"
        response = Response(bank_html().encode())
        with patch("bingo.receipts.build_opener") as factory:
            factory.return_value.open.return_value = response
            self.assertEqual(receipts.fetch_receipt(REFERENCE)["reference"], REFERENCE)
            request = factory.return_value.open.call_args.args[0]
            self.assertEqual(request.full_url, receipts.receipt_url(REFERENCE))
            self.assertEqual(factory.return_value.open.call_args.kwargs["timeout"], receipts.LOOKUP_TIMEOUT_SECONDS)
            self.assertTrue(any(isinstance(handler, receipts._NoRedirect) for handler in factory.call_args.args))
            factory.return_value.open.side_effect = URLError("private network details")
            with self.assertRaisesRegex(receipts.ReceiptError, "^lookup_unavailable$"):
                receipts.fetch_receipt(REFERENCE)
        with self.assertRaises(receipts.ReceiptError):
            receipts.parse_receipt("x" * (receipts.MAX_BYTES + 1))

    def test_transport_diagnostics_classify_errors_without_exposing_raw_details(self):
        for error, detail in ((URLError(TimeoutError("private connection details")), "timeout"),
                              (URLError(ssl.SSLCertVerificationError("private certificate details")), "certificate_verification"),
                              (URLError(OSError("private network details")), "network_connection")):
            with self.subTest(detail=detail), patch("bingo.receipts.build_opener") as factory:
                factory.return_value.open.side_effect = error
                with self.assertRaises(receipts.ReceiptError) as caught:
                    receipts.fetch_receipt(REFERENCE)
                self.assertEqual(str(caught.exception), "lookup_unavailable")
                self.assertEqual(caught.exception.detail, detail)

    def test_receipt_lookup_retries_one_transient_failure_but_not_certificate_or_parse_failures(self):
        expected = bank_fields()
        with patch("bingo.receipts._fetch_receipt_once", side_effect=[receipts.ReceiptError("lookup_unavailable", "timeout"), expected]) as fetch:
            self.assertEqual(receipts.fetch_receipt(REFERENCE), expected)
            self.assertEqual(fetch.call_count, 2)
        for error in (receipts.ReceiptError("lookup_unavailable", "certificate_verification"), receipts.ReceiptError("invalid_bank_response")):
            with patch("bingo.receipts._fetch_receipt_once", side_effect=error) as fetch, self.assertRaises(receipts.ReceiptError):
                receipts.fetch_receipt(REFERENCE)
            self.assertEqual(fetch.call_count, 1)
        with patch("bingo.receipts._fetch_receipt_once", side_effect=receipts.ReceiptError("lookup_unavailable", "timeout")) as fetch, self.assertRaises(receipts.ReceiptError):
            receipts.fetch_receipt(REFERENCE)
        self.assertEqual(fetch.call_count, 2)


class MessageDepositTests(unittest.TestCase):
    def make_settings(self, path):
        return Settings(database_path=path, demo_mode=False, bot_token=TOKEN, owner_telegram_id="1234",
                        funds_mode="manual", deposit_instructions="Telebirr: Test Receiver, phone 0922222222",
                        webhook_secret="test_webhook_secret_" + "x" * 32, webapp_url="https://bingo.example.test")

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.settings = self.make_settings(str(Path(self.temp.name) / "receipts.db"))
        self.engine = Engine(self.settings)
        self.wallet = Wallet(self.engine)
        for uid in ("1234", "200", "300"):
            self.engine.register_user(uid, "Test user")

    def mode(self, mode):
        return self.wallet.update_members("1234", verification={"mode":mode,"recipient_phone":RECEIVER,"recipient_name":"Sample Receiver"})

    def submit(self, reference=REFERENCE, uid="200", sender_phone=SENDER):
        return self.wallet.create(uid, "deposit", "250", "message-key-" + reference,
                                  message=sms(reference), sender_phone=sender_phone)

    def seed_sender(self):
        request = self.submit("TESTFIRST1")
        self.wallet.review("1234", request["id"], "approve", verified=True)

    def test_saved_receiving_account_enables_api_and_chat_deposits_without_extra_instructions(self):
        def auth_headers(uid):
            return {"X-Telegram-Init-Data": signed_data({"user": json.dumps({"id": uid, "first_name": "Test"}), "auth_date": str(int(time.time()))})}
        self.settings = replace(self.settings, deposit_instructions="")
        self.engine = Engine(self.settings)
        self.wallet = Wallet(self.engine)
        with TestClient(create_app(self.settings)) as client:
            saved = client.put("/api/owner/settings", headers=auth_headers(1234), json={"verification": {
                "mode": "automatic", "recipient_phone": "0922222222", "recipient_name": "Sample Receiver"}})
            self.assertEqual(saved.status_code, 200)
            self.assertIn("Sample Receiver", saved.json()["instructions"])
            self.assertIn("+" + RECEIVER, saved.json()["instructions"])
            player = client.get("/api/wallet", headers=auth_headers(200)).json()
            self.assertEqual(player["instructions"], saved.json()["instructions"])
        # Existing saved accounts also work after a fresh engine/process starts.
        restarted = Engine(self.settings)
        response = reply_for({"update_id": 9500, "message": {"chat": {"id": 200, "type": "private"},
                             "from": {"id": 200}, "text": "/deposit"}}, self.settings, restarted)
        self.assertIn("sender's full Telebirr phone", response["text"])
        with patch("bingo.receipts.fetch_receipt", return_value=bank_fields()):
            self.assertEqual(self.submit()["status"], "approved")

    def test_receiving_account_changes_are_reflected_without_stale_generated_instructions(self):
        self.settings = replace(self.settings, deposit_instructions="")
        self.engine = Engine(self.settings)
        self.wallet = Wallet(self.engine)
        # A blank row from an older database must not hide saved account details.
        with self.engine._transaction() as db:
            db.execute("INSERT INTO metadata(key,value) VALUES ('deposit_instructions','') ON CONFLICT (key) DO UPDATE SET value='' ")
        self.mode("automatic")
        self.wallet.update_members("1234", verification={"mode": "automatic", "recipient_phone": "0933333333", "recipient_name": "Updated Receiver"})
        instructions = Wallet(Engine(self.settings)).state("200")["instructions"]
        self.assertIn("Updated Receiver", instructions)
        self.assertIn("+251933333333", instructions)
        self.assertNotIn("Sample Receiver", instructions)
        self.assertNotIn(RECEIVER, instructions)
        custom = "Bank account instructions supplied by owner"
        self.wallet.update_members("1234", instructions=custom)
        self.assertEqual(self.wallet.state("200")["instructions"], custom)

    def test_incomplete_receiving_account_does_not_enable_deposits(self):
        self.settings = replace(self.settings, deposit_instructions="")
        self.engine = Engine(self.settings)
        self.wallet = Wallet(self.engine)
        for name, number in (("", ""), ("Sample Receiver", ""), ("", RECEIVER)):
            self.wallet.update_members("1234", verification={"mode": "manual", "recipient_phone": number, "recipient_name": name})
            self.assertEqual(self.wallet.state("200")["instructions"], "")
            with self.assertRaisesRegex(GameError, "not configured"):
                self.submit()

    def test_manual_default_accepts_message_without_image_and_redacts_balance(self):
        with patch("bingo.receipts.fetch_receipt") as fetch:
            result = self.submit()
            fetch.assert_not_called()
        self.assertEqual(result["status"], "pending")
        self.assertEqual(result["evidence_type"], "message")
        evidence = self.wallet.receipt("1234", result["id"])
        self.assertIsNone(evidence["data_url"])
        self.assertNotIn("999.99", evidence["message"])
        self.assertEqual(self.submit()["id"], result["id"])
        self.assertEqual(self.wallet.state("200")["balance"], "0")
        with self.assertRaises(GameError):
            self.submit(uid="300")

    def test_trial_checks_never_credit_and_owner_configuration_is_required(self):
        with self.assertRaises(GameError):
            self.wallet.update_members("300", verification={"mode":"automatic","recipient_phone":RECEIVER,"recipient_name":""})
        with self.assertRaises(GameError):
            self.wallet.update_members("1234", verification={"mode":"check","recipient_phone":"","recipient_name":""})
        with self.assertRaises(GameError):
            self.wallet.update_members("1234", verification={"mode":"automatic","recipient_phone":RECEIVER,"recipient_name":"  "})
        self.mode("check")
        with patch("bingo.receipts.fetch_receipt", return_value=bank_fields()):
            result = self.submit()
        self.assertEqual(result["verification"], "verified")
        self.assertEqual(result["status"], "pending")
        self.assertEqual(self.wallet.state("200")["balance"], "0")

    def test_first_deposit_with_masked_accounts_auto_credits_without_review(self):
        self.mode("automatic")
        masked_fields = lambda reference: {**bank_fields(reference),"payer_phone":"2519****1111","receiver_phone":"2519****2222"}
        with patch("bingo.receipts.fetch_receipt", return_value=masked_fields(REFERENCE)):
            result = self.submit()
        self.assertEqual(result["status"], "approved")
        self.assertEqual(self.wallet.state("200")["balance"], "250")
        with patch("bingo.receipts.fetch_receipt", return_value=masked_fields("TESTMASK01")) as bank:
            masked = self.submit("TESTMASK01")
            self.wallet.verify_deposit("200", masked["id"])
            self.assertEqual(bank.call_count, 1)
        self.assertEqual(masked["status"], "approved")
        self.assertEqual(self.wallet.state("200")["balance"], "500")
        with self.engine._transaction() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM wallet_ledger WHERE request_id=?", (masked["id"],)).fetchone()[0], 1)

    def test_different_payers_and_shared_payer_accounts_do_not_need_prior_approval(self):
        self.mode("automatic")
        with patch("bingo.receipts.fetch_receipt", return_value=bank_fields()):
            first = self.submit()
        self.assertEqual(first["status"], "approved")
        other_payer = lambda reference: {**bank_fields(reference),"payer_phone":"2517****7777","payer_name":"Different Payer"}
        with patch("bingo.receipts.fetch_receipt", return_value=other_payer("TESTOTHER1")):
            masked = self.submit("TESTOTHER1", sender_phone="0777777777")
        self.assertEqual(masked["status"], "approved")
        self.assertEqual(self.wallet.state("200")["balance"], "500")
        with patch("bingo.receipts.fetch_receipt", return_value=other_payer("TESTSHARE1")):
            shared = self.submit("TESTSHARE1", uid="300", sender_phone="0777777777")
        self.assertEqual(shared["status"], "approved")
        self.assertEqual(self.wallet.state("300")["balance"], "250")

    def test_legacy_approval_without_bank_name_does_not_block_masked_sender(self):
        self.seed_sender()
        self.mode("automatic")
        with patch("bingo.receipts.fetch_receipt", return_value={**bank_fields(),"payer_phone":"2519****1111"}):
            result = self.submit()
        self.assertEqual(result["status"], "approved")
        self.assertEqual(self.wallet.state("200")["balance"], "500")

    def test_concurrent_players_claiming_one_receipt_credit_only_first_claimant(self):
        self.mode("automatic")
        barrier = threading.Barrier(2)
        def claim(uid):
            barrier.wait(timeout=5)
            try:
                return self.submit(uid=uid)["status"]
            except GameError as error:
                return error.code
        with patch("bingo.receipts.fetch_receipt", return_value=bank_fields()), ThreadPoolExecutor(max_workers=2) as workers:
            outcomes = list(workers.map(claim, ("200", "300")))
        self.assertCountEqual(outcomes, ["approved", "duplicate_transfer"])
        self.assertEqual(sum(Fraction(self.wallet.state(uid)["balance"]) for uid in ("200", "300")), 250)
        with self.engine._transaction() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM money_requests WHERE reference=?", (REFERENCE,)).fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM wallet_ledger WHERE reason='deposit'").fetchone()[0], 1)

    def test_masked_receiver_mismatch_never_credits_a_previously_verified_sender(self):
        self.seed_sender()
        self.mode("automatic")
        for index, update in enumerate(({"receiver_name":"Different Receiver"}, {"receiver_phone":"2519****9999"},
                                        {"amount":"251.74 Birr"}, {"status":"Pending"}, {"date":"01-01-2020 00:00:00"})):
            reference = f"TESTFAIL{index:02d}"
            with self.subTest(update=update), patch("bingo.receipts.fetch_receipt", return_value={**bank_fields(reference),"receiver_phone":"2519****2222",**update}):
                result = self.submit(reference)
                self.assertEqual(result["status"], "pending")
        self.assertEqual(self.wallet.state("200")["balance"], "250")

    def test_repeated_and_concurrent_checks_credit_once_without_holding_room_lock(self):
        self.seed_sender()
        self.mode("automatic")
        def fetch(reference):
            # A separate room transaction can complete while the bank is read.
            self.engine.state("200")
            return bank_fields(reference)
        with patch("bingo.receipts.fetch_receipt", side_effect=fetch) as bank:
            result = self.submit()
            with ThreadPoolExecutor(max_workers=2) as workers:
                list(workers.map(lambda _: self.wallet.verify_deposit("200", result["id"]), range(2)))
            self.assertEqual(bank.call_count, 1)
        self.assertEqual(result["status"], "approved")
        self.assertEqual(self.wallet.state("200")["balance"], "500")
        with self.engine._transaction() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM wallet_ledger WHERE request_id=?", (result["id"],)).fetchone()[0], 1)

    def test_network_failure_is_persistent_pending_and_retry_is_throttled(self):
        self.mode("automatic")
        with patch("bingo.receipts.fetch_receipt", side_effect=receipts.ReceiptError("lookup_unavailable")) as bank:
            result = self.submit()
            self.wallet.verify_deposit("200", result["id"])
            self.assertEqual(bank.call_count, 1)
        self.assertEqual(result["status"], "pending")
        self.assertEqual(result["verification_reason"], "lookup_unavailable")
        self.assertEqual(Wallet(Engine(self.settings)).state("200")["requests"][0]["verification"], "review")
        with self.assertRaises(GameError):
            self.wallet.verify_deposit("300", result["id"])

    def test_owner_changes_and_admin_rejection_while_fetching_prevent_auto_credit(self):
        self.seed_sender()
        self.mode("automatic")
        def change_mode(reference):
            self.mode("manual")
            return bank_fields(reference)
        with patch("bingo.receipts.fetch_receipt", side_effect=change_mode):
            result = self.submit()
        self.assertEqual(result["verification_reason"], "settings_changed")
        self.mode("automatic")
        def reject(reference):
            request = self.wallet.queue("1234")["requests"][-1]
            self.wallet.review("1234", request["id"], "reject", note="Checked before credit")
            return bank_fields(reference)
        with patch("bingo.receipts.fetch_receipt", side_effect=reject):
            rejected = self.submit("TESTREJECT")
        self.assertEqual(rejected["status"], "rejected")
        self.assertEqual(self.wallet.state("200")["balance"], "250")

    def test_api_requires_authenticated_ownership_and_preserves_screenshot_flow(self):
        def headers(uid):
            return {"X-Telegram-Init-Data":signed_data({"auth_date":str(int(time.time())),"user":json.dumps({"id":uid})})}
        with TestClient(create_app(self.settings)) as client:
            body = {"amount":"250","key":"api-message-key-12345","message":sms(),"sender_phone":SENDER}
            self.assertEqual(client.post("/api/wallet/deposits", json=body).status_code, 401)
            with patch("bingo.receipts.fetch_receipt", return_value=bank_fields()):
                result = client.post("/api/wallet/deposits", json=body, headers=headers(200))
            self.assertEqual(result.status_code, 200)
            request_id = result.json()["id"]
            self.assertEqual(client.post(f"/api/wallet/deposits/{request_id}/verify", headers=headers(300)).status_code, 403)
            self.assertEqual(client.get(f"/api/admin/funding/{request_id}/receipt", headers=headers(200)).status_code, 403)
            self.assertEqual(REFERENCE, client.get(f"/api/admin/funding/{request_id}/receipt", headers=headers(1234)).json()["message"])

    def test_retry_endpoint_does_not_expose_archived_requests_to_staff(self):
        result = self.submit()
        self.wallet.review("1234", result["id"], "approve", verified=True)
        self.wallet.update_members("1234", member="300")
        with self.assertRaises(GameError):
            self.wallet.verify_deposit("300", result["id"])
        self.assertEqual(self.wallet.verify_deposit("200", result["id"])["status"], "approved")

    def test_chat_flow_survives_restart_and_duplicate_delivery_without_duplicate_credit(self):
        update_id = 0
        def send(text, engine=None):
            nonlocal update_id
            update_id += 1
            return reply_for({"update_id":update_id,"message":{"chat":{"id":200,"type":"private"},"from":{"id":200,"first_name":"Test"},"text":text}}, self.settings, engine or self.engine)["text"]
        self.assertIn("phone", send("/deposit"))
        self.assertIn("transaction ID", send("0911111111", Engine(self.settings)))
        with patch("bingo.receipts.fetch_receipt", return_value=bank_fields()):
            self.assertIn("saved", send(sms()))
        self.assertIn("already saved", send(sms()))
        self.assertEqual(len(self.wallet.state("200")["requests"]), 1)
        self.assertIn("cancelled", send("/canceldeposit"))
        self.assertIsNone(reply_for({"message":{"chat":{"id":300,"type":"private"},"from":{"id":200},"text":"/deposit"}}, self.settings, self.engine))

    def test_chat_update_retry_returns_cached_prompt_after_delivery_failure(self):
        update = {"update_id":900,"message":{"chat":{"id":200,"type":"private"},"from":{"id":200},"text":"/deposit"}}
        first = reply_for(update, self.settings, self.engine)
        update["update_id"] = 901
        update["message"]["text"] = "0911111111"
        prompt = reply_for(update, self.settings, self.engine)
        self.assertEqual(reply_for(update, self.settings, Engine(self.settings)), prompt)
        with self.engine._transaction() as db:
            self.assertEqual(db.execute("SELECT step FROM deposit_chats WHERE user_id='200'").fetchone()[0], "message")
