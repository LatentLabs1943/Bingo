from concurrent.futures import ThreadPoolExecutor
from fractions import Fraction
import json
import threading
import time
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from bingo import receipts
from bingo.bot import reply_for
from bingo.engine import Engine, GameError
from bingo.profiles import Profiles
from bingo.server import create_app
from bingo.wallet import Wallet
from tests import test_receipts as fixtures
from tests.test_api import signed_data


def headers(uid):
    return {"X-Telegram-Init-Data": signed_data({"auth_date": str(int(time.time())), "user": json.dumps({"id": uid, "first_name": "Test"})})}


class ReferenceDepositTests(unittest.TestCase):
    setUp = fixtures.MessageDepositTests.setUp
    make_settings = fixtures.MessageDepositTests.make_settings
    mode = fixtures.MessageDepositTests.mode

    def submit(self, text=fixtures.REFERENCE, uid="200", sender=fixtures.SENDER, key="reference-deposit-key1"):
        return self.wallet.deposit_from_reference(uid, text, sender, key)

    def test_id_message_and_receipt_link_extract_the_same_reference(self):
        for text in (fixtures.REFERENCE.lower(), "  " + fixtures.REFERENCE + "  ", fixtures.sms(), receipts.receipt_url(fixtures.REFERENCE)):
            self.assertEqual(receipts.message_reference(text), fixtures.REFERENCE)
        with self.assertRaises(receipts.ReceiptError):
            receipts.message_reference("https://example.com/receipt/TESTA12345")

    def test_only_official_receipt_amount_is_credited_and_sms_is_not_stored(self):
        self.mode("automatic")
        forged = fixtures.sms().replace("250.00", "999999.99").replace("SAMPLE RECEIVER", "FAKE RECIPIENT")
        with patch("bingo.receipts.fetch_receipt", return_value=fixtures.bank_fields()) as fetch:
            result = self.submit(forged)
            retry = self.submit(fixtures.REFERENCE)
        self.assertEqual(fetch.call_count, 1)
        self.assertEqual(result["id"], retry["id"])
        self.assertEqual(result["status"], "approved")
        self.assertEqual(Fraction(result["amount"]), 250)
        self.assertEqual(Fraction(self.wallet.state("200")["balance"]), 250)
        evidence = self.wallet.receipt("1234", result["id"])
        self.assertEqual(evidence["message"], fixtures.REFERENCE)
        self.assertEqual(evidence["bank_report"]["receipt"]["payer_name"], "Sample Payer")
        self.assertEqual(evidence["bank_report"]["receipt"]["amount"], "250.00 Birr")

    def test_unavailable_or_invalid_amount_cannot_create_an_approvable_request(self):
        for response in (receipts.ReceiptError("lookup_unavailable"), {**fixtures.bank_fields(), "amount": "0 Birr"},
                         {**fixtures.bank_fields(), "amount": "999999999 Birr"}, {**fixtures.bank_fields(), "amount": "250 USD"}):
            with self.subTest(response=type(response).__name__):
                with patch("bingo.receipts.fetch_receipt", **({"side_effect": response} if isinstance(response, Exception) else {"return_value": response})):
                    with self.assertRaises(GameError) as error:
                        self.submit()
                self.assertEqual(error.exception.code, "receipt_unavailable")
                self.assertEqual(self.wallet.state("200")["requests"], [])
                self.assertEqual(self.wallet.state("200")["balance"], "0")
        with patch("bingo.receipts.fetch_receipt", return_value=fixtures.bank_fields()):
            self.assertEqual(self.submit()["status"], "pending")

    def test_sender_last_four_is_checked_against_deposit_number_not_registration(self):
        self.mode("automatic")
        Profiles(self.engine).save("200", "0933333333")
        bank = {**fixtures.bank_fields(), "payer_phone": "2517****1111"}
        with patch("bingo.receipts.fetch_receipt", return_value=bank):
            result = self.submit(sender=fixtures.SENDER)
        self.assertEqual(result["status"], "approved")
        self.assertEqual(self.wallet.state("200")["registered_phone"], "251933333333")
        self.assertEqual(self.wallet.state("200")["payout_account"], "Telebirr " + fixtures.SENDER)

    def test_wrong_sender_receiver_status_or_date_never_auto_credits(self):
        self.mode("automatic")
        for index, change in enumerate(({"payer_phone": "2519****9999"}, {"receiver_name": "Wrong Receiver"},
                                        {"status": "Pending"}, {"date": "01-01-2020 00:00:00"})):
            ref = f"TESTFAIL{index}1"
            with patch("bingo.receipts.fetch_receipt", return_value={**fixtures.bank_fields(ref), **change}):
                result = self.submit(text=ref, key=f"reference-failed-key{index}")
            self.assertEqual(result["status"], "pending")
            self.assertEqual(result["verification"], "review")
        self.assertEqual(self.wallet.state("200")["balance"], "0")

    def test_two_players_claiming_one_receipt_credit_only_once(self):
        self.mode("automatic")
        barrier = threading.Barrier(2)
        def bank(reference):
            barrier.wait(timeout=10)
            return fixtures.bank_fields(reference)
        def claim(uid):
            try:
                return self.submit(uid=uid, key="concurrent-reference-" + uid)["status"]
            except GameError as error:
                return error.code
        with patch("bingo.receipts.fetch_receipt", side_effect=bank), ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(claim, ("200", "300")))
        self.assertCountEqual(outcomes, ["approved", "duplicate_transfer"])
        total = sum(Fraction(self.wallet.state(uid)["balance"]) for uid in ("200", "300"))
        self.assertEqual(total, 250)
        with self.engine._transaction() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM wallet_ledger WHERE reason='deposit'").fetchone()[0], 1)

    def test_api_accepts_id_without_amount_and_ignores_legacy_declared_amount(self):
        self.mode("automatic")
        with TestClient(create_app(self.settings)) as client:
            body = {"key": "api-reference-key-001", "message": fixtures.REFERENCE, "sender_phone": fixtures.SENDER}
            self.assertEqual(client.post("/api/wallet/deposits", json=body).status_code, 401)
            with patch("bingo.receipts.fetch_receipt", return_value=fixtures.bank_fields()):
                result = client.post("/api/wallet/deposits", json={**body, "amount": "999999"}, headers=headers(200))
            self.assertEqual(result.status_code, 200)
            self.assertEqual(Fraction(result.json()["amount"]), 250)
            self.assertEqual(client.post("/api/wallet/deposits", json={**body, "receipt": "wrong"}, headers=headers(200)).status_code, 409)

    def test_registration_phone_is_private_and_survives_restart(self):
        with TestClient(create_app(self.settings)) as client:
            self.assertEqual(client.put("/api/profile", json={"phone": "0911111111"}).status_code, 401)
            self.assertEqual(client.put("/api/profile", json={"phone": "invalid"}, headers=headers(200)).status_code, 422)
            self.assertEqual(client.put("/api/profile", json={"phone": "0911111111"}, headers=headers(200)).status_code, 200)
            self.assertEqual(client.put("/api/profile", json={"phone": "0944444444"}, headers=headers(400)).status_code, 200)
            self.assertEqual(client.get("/api/wallet", headers=headers(400)).json()["balance"], "0")
            self.assertEqual(client.get("/api/profile", headers=headers(300)).json()["phone"], "")
        self.assertEqual(Profiles(Engine(self.settings)).state("200")["phone"], fixtures.SENDER)
        self.assertEqual(Wallet(Engine(self.settings)).state("200")["registered_phone"], fixtures.SENDER)

    def test_chat_registration_retry_and_reference_deposit_use_saved_phone(self):
        index = 10000
        def send(text, query=None):
            nonlocal index
            index += 1
            update = {"update_id": index if query is None else query, "message": {
                "chat": {"id": 200, "type": "private"}, "from": {"id": 200}, "text": text}}
            return reply_for(update, self.settings, Engine(self.settings))
        self.assertIn("full phone number", send("/register")["text"])
        saved = send("0911111111", query=11000)
        self.assertIn("Registration complete", saved["text"])
        self.assertEqual(send("0911111111", query=11000), saved)
        self.assertIn("registered phone", send("/deposit")["text"])
        prompt = send("/depositphone")
        self.assertIn("transaction ID", prompt["text"])
        self.mode("automatic")
        with patch("bingo.receipts.fetch_receipt", return_value=fixtures.bank_fields()):
            credited = send(fixtures.REFERENCE, query=11001)
        self.assertIn("credited: 250.00", credited["text"])
        self.assertEqual(send(fixtures.REFERENCE, query=11001), credited)
        self.assertEqual(Fraction(self.wallet.state("200")["balance"]), 250)

    def test_owner_inspection_checks_even_approved_receipts_without_any_money_changes(self):
        self.mode("automatic")
        with patch("bingo.receipts.fetch_receipt", return_value=fixtures.bank_fields()):
            request = self.submit()
        before = self.wallet.state("200")
        with TestClient(create_app(self.settings)) as client, patch("bingo.receipts.fetch_receipt", return_value=fixtures.bank_fields()) as fetch:
            url = f"/api/owner/funding/{request['id']}/inspect"
            self.assertEqual(client.get(url).status_code, 403)
            self.assertEqual(client.get(url, headers=headers(200)).status_code, 403)
            self.wallet.update_members("1234", member="300")
            self.assertEqual(client.get(url, headers=headers(300)).status_code, 403)
            fetch.assert_not_called()
            checked = client.get(url, headers=headers(1234))
            self.assertEqual(checked.status_code, 200)
            self.assertTrue(checked.json()["read_only"])
            self.assertEqual(checked.json()["verification"], "verified")
            fetch.assert_called_once()
        self.assertEqual(self.wallet.state("200"), before)
        with patch("bingo.receipts.fetch_receipt", side_effect=receipts.ReceiptError("lookup_unavailable", "timeout")):
            checked = self.wallet.inspect_deposit("1234", request["id"])
        self.assertEqual(checked["bank_report"]["failure"], "timeout")
        self.assertEqual(self.wallet.state("200"), before)
        with self.engine._transaction() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM wallet_ledger WHERE reason='deposit'").fetchone()[0], 1)
