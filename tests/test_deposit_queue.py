from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from fractions import Fraction
import json
import threading
import time
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from bingo import receipts
from bingo.bot import reply_for
from bingo.deposit_worker import DepositWorker
from bingo.engine import Engine, GameError
from bingo.server import create_app
from bingo.wallet import Wallet
from tests import test_receipts as fixtures
from tests.test_reference_deposits import headers


class DepositQueueTests(unittest.TestCase):
    setUp = fixtures.MessageDepositTests.setUp
    mode = fixtures.MessageDepositTests.mode

    def make_settings(self, path):
        return replace(fixtures.MessageDepositTests.make_settings(self, path), deposit_worker_mode=True)

    def enqueue(self, reference=fixtures.REFERENCE, uid="200", key="queue-deposit-key-001"):
        return self.wallet.deposit_from_reference(uid, reference, fixtures.SENDER, key)

    def job(self, request_id):
        with self.engine._transaction() as db:
            return dict(db.execute("SELECT * FROM deposit_jobs WHERE id=?", (request_id,)).fetchone())

    def test_enqueue_is_durable_idempotent_private_and_does_not_call_bank(self):
        self.mode("automatic")
        with patch("bingo.receipts.fetch_receipt") as bank:
            request = self.enqueue()
            self.assertEqual(request["id"], self.enqueue()["id"])
            bank.assert_not_called()
        self.assertTrue(request["queued"])
        self.assertIsNone(request["amount"])
        self.assertEqual(self.wallet.state("200")["balance"], "0")
        restarted = Wallet(Engine(self.settings))
        self.assertEqual(restarted.state("200")["requests"][0]["id"], request["id"])
        self.assertEqual(restarted.state("300")["requests"], [])
        with self.assertRaises(GameError):
            restarted.jobs.get("300", request["id"])
        self.assertEqual(restarted.funding_history("1234")["requests"][0]["id"], request["id"])
        self.assertEqual(restarted.queue("1234")["requests"][0]["id"], request["id"])

    def test_worker_reads_amount_from_bank_and_credits_exactly_once(self):
        self.mode("automatic")
        request = self.enqueue()
        worker = DepositWorker(self.wallet, lookup=lambda reference: fixtures.bank_fields(reference))
        dry = worker.run_once()
        self.assertTrue(dry["results"][0]["would_credit"])
        self.assertEqual(self.job(request["id"])["attempts"], 0)
        self.assertTrue(worker.run_once(dry_run=False)["results"][0]["credited"])
        self.assertEqual(worker.run_once(dry_run=False)["processed"], 0)
        self.assertEqual(self.wallet.state("200")["balance"], "250")
        self.assertEqual(self.wallet.state("200")["requests"][0]["amount"], "250")
        self.assertEqual(self.enqueue()["status"], "approved")
        with self.engine._transaction() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM wallet_ledger WHERE request_id=?", (request["id"],)).fetchone()[0], 1)

    def test_one_receipt_cannot_be_reserved_by_two_players_or_a_screenshot(self):
        self.enqueue()
        for uid in ("200", "300"):
            with self.assertRaises(GameError) as error:
                self.enqueue(uid=uid, key="another-queue-key-001")
            self.assertEqual(error.exception.code, "duplicate_transfer")
        from tests.test_wallet import RECEIPT
        with self.assertRaises(GameError) as error:
            self.wallet.create("300", "deposit", "250", "screenshot-conflict-01", reference=fixtures.REFERENCE,
                               account="Test sender account", receipt=RECEIPT)
        self.assertEqual(error.exception.code, "duplicate_transfer")

    def test_timeout_leaves_unknown_amount_queued_then_retries_with_backoff(self):
        self.mode("automatic")
        request = self.enqueue()
        def unavailable(reference):
            raise receipts.ReceiptError("lookup_unavailable", "timeout")
        result = DepositWorker(self.wallet, lookup=unavailable).run_once(dry_run=False)
        self.assertFalse(result["results"][0]["credited"])
        job = self.job(request["id"])
        self.assertEqual(job["status"], "pending")
        self.assertIsNone(job["request_id"])
        self.assertGreater(job["next_attempt"], time.time() + 50)
        worker = DepositWorker(self.wallet, lookup=lambda reference: fixtures.bank_fields(reference))
        self.assertEqual(worker.run_once(dry_run=False)["processed"], 0)
        with self.engine._transaction() as db:
            db.execute("UPDATE deposit_jobs SET next_attempt=0 WHERE id=?", (request["id"],))
        self.assertTrue(worker.run_once(dry_run=False)["results"][0]["credited"])

    def test_manual_trial_and_mismatched_receipts_do_not_auto_credit(self):
        self.enqueue()
        worker = DepositWorker(self.wallet, lookup=lambda reference: fixtures.bank_fields(reference))
        self.assertEqual(worker.run_once(dry_run=False)["processed"], 0)
        self.mode("check")
        self.assertFalse(worker.run_once(dry_run=False)["results"][0]["credited"])
        self.assertEqual(self.wallet.state("200")["balance"], "0")
        self.mode("automatic")
        self.enqueue("TESTWRONG1", key="wrong-receiver-queue-01")
        bad = DepositWorker(self.wallet, lookup=lambda reference: {**fixtures.bank_fields(reference), "receiver_name": "Wrong Receiver"})
        self.assertFalse(bad.run_once(dry_run=False)["results"][0]["credited"])
        self.assertEqual(self.wallet.state("200")["balance"], "0")

    def test_invalid_amount_never_creates_a_money_request(self):
        self.mode("automatic")
        request = self.enqueue()
        result = DepositWorker(self.wallet, lookup=lambda reference: {**fixtures.bank_fields(reference), "amount": "999 USD"}).run_once(dry_run=False)
        self.assertFalse(result["results"][0]["credited"])
        self.assertEqual(self.job(request["id"])["status"], "review")
        with self.engine._transaction() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM money_requests").fetchone()[0], 0)

    def test_rejection_during_lookup_invalidates_the_worker_lease(self):
        self.mode("automatic")
        request = self.enqueue()
        def reject(reference):
            self.wallet.review("1234", request["id"], "reject", note="Test rejection")
            return fixtures.bank_fields(reference)
        result = DepositWorker(self.wallet, lookup=reject).run_once(dry_run=False)
        self.assertEqual(result["results"][0]["status"], "rejected")
        self.assertEqual(self.wallet.state("200")["balance"], "0")
        with self.assertRaises(GameError):
            self.wallet.review("1234", request["id"], "approve", verified=True)

    def test_receiving_settings_change_during_lookup_keeps_job_pending(self):
        self.mode("automatic")
        request = self.enqueue()
        def change(reference):
            self.wallet.update_members("1234", verification={"mode":"automatic", "recipient_phone":fixtures.RECEIVER, "recipient_name":"Changed Receiver"})
            return fixtures.bank_fields(reference)
        result = DepositWorker(self.wallet, lookup=change).run_once(dry_run=False)
        self.assertFalse(result["results"][0]["credited"])
        self.assertEqual(self.job(request["id"])["reason"], "settings_changed")

    def test_expired_lease_is_reclaimed_and_stale_worker_cannot_settle(self):
        self.mode("automatic")
        request = self.enqueue()
        with self.engine._transaction() as db:
            db.execute("UPDATE deposit_jobs SET status='checking',lease_token='dead-worker',lease_until=0 WHERE id=?", (request["id"],))
        worker = DepositWorker(self.wallet, lookup=lambda reference: fixtures.bank_fields(reference))
        self.assertTrue(worker.run_once(dry_run=False)["results"][0]["credited"])
        with self.assertRaises(GameError):
            self.wallet.create("200", "deposit", "250", "queue-deposit-key-001", message=fixtures.REFERENCE,
                               sender_phone=fixtures.SENDER, _bank=fixtures.bank_fields(),
                               _job=(request["id"],"dead-worker",{"mode":"automatic"}))

    def test_concurrent_workers_credit_one_job_once(self):
        self.mode("automatic")
        request = self.enqueue()
        def run(_):
            return DepositWorker(self.wallet, lookup=lambda reference: fixtures.bank_fields(reference)).run_once(dry_run=False)
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(run, range(2)))
        self.assertEqual(self.wallet.state("200")["balance"], "250")
        with self.engine._transaction() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM wallet_ledger WHERE request_id=?", (request["id"],)).fetchone()[0], 1)

    def test_queue_limit_allows_conversion_of_five_jobs(self):
        self.mode("automatic")
        jobs = [self.enqueue(f"TESTQ0000{i}", key=f"limit-queue-key-{i:04}") for i in range(5)]
        with self.assertRaises(GameError):
            self.enqueue("TESTQ00009", key="limit-queue-key-0009")
        result = DepositWorker(self.wallet, lookup=lambda reference: fixtures.bank_fields(reference)).run_once(dry_run=False, limit=5)
        self.assertEqual(len(result["results"]), 5)
        self.assertTrue(all(r["credited"] for r in result["results"]))
        self.assertEqual(Fraction(self.wallet.state("200")["balance"]), 1250)

    def test_api_and_bot_queue_without_a_bank_lookup(self):
        self.mode("automatic")
        with TestClient(create_app(self.settings)) as client, patch("bingo.receipts.fetch_receipt") as bank:
            result = client.post("/api/wallet/deposits", headers=headers(200), json={"message":fixtures.REFERENCE,"sender_phone":fixtures.SENDER,"key":"api-queued-key-00001","amount":"999999"})
            self.assertEqual(result.status_code, 200)
            self.assertIsNone(result.json()["amount"])
            self.assertTrue(result.json()["queued"])
            self.assertEqual(client.get("/api/wallet",headers=headers(200)).json()["requests"][0]["verification"], "queued")
            self.assertEqual(client.post(f"/api/wallet/deposits/{result.json()['id']}/verify", headers=headers(300)).status_code, 403)
            bank.assert_not_called()
        counter = 120000
        def send(text):
            nonlocal counter
            counter += 1
            return reply_for({"update_id":counter,"message":{"chat":{"id":300,"type":"private"},"from":{"id":300},"text":text}},self.settings,self.engine)
        send("/deposit")
        send(fixtures.SENDER)
        with patch("bingo.receipts.fetch_receipt") as bank:
            self.assertIn("queued for automatic verification", send("TESTBOT001")["text"])
            bank.assert_not_called()


if __name__ == "__main__":
    unittest.main()
