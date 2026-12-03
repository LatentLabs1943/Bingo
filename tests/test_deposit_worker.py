from concurrent.futures import ThreadPoolExecutor
from fractions import Fraction
import json
import time
import unittest
from unittest.mock import patch

from bingo import receipts
from bingo.deposit_worker import DepositWorker
from tests import test_receipts as fixtures


class DepositWorkerTests(unittest.TestCase):
    setUp = fixtures.MessageDepositTests.setUp
    make_settings = fixtures.MessageDepositTests.make_settings
    mode = fixtures.MessageDepositTests.mode

    def pending(self, reference=fixtures.REFERENCE, *, amount="250"):
        self.mode("manual")
        request = self.wallet.create("200", "deposit", amount, "worker-deposit-key-" + reference,
                                     message=reference, sender_phone=fixtures.SENDER)
        self.mode("automatic")
        return request

    def snapshot(self):
        with self.engine._transaction() as db:
            return {table: [dict(row) for row in db.execute("SELECT * FROM " + table + " ORDER BY 1").fetchall()]
                    for table in ("money_requests", "deposit_messages", "wallets", "wallet_ledger")}

    def test_dry_run_checks_real_rules_without_changing_evidence_or_balance(self):
        self.pending()
        before = self.snapshot()
        worker = DepositWorker(self.wallet, lookup=lambda reference: fixtures.bank_fields(reference))
        result = worker.run_once()
        self.assertTrue(result["results"][0]["would_credit"])
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(worker.run_once()["processed"], 0)  # Do not hammer the bank in watch mode.

    def test_apply_credits_once_and_restart_skips_approved_request(self):
        request = self.pending()
        worker = DepositWorker(self.wallet, lookup=lambda reference: fixtures.bank_fields(reference))
        self.assertTrue(worker.run_once(dry_run=False)["results"][0]["credited"])
        restarted = DepositWorker(self.wallet, lookup=lambda reference: self.fail("Approved receipt was fetched again"))
        self.assertEqual(restarted.run_once(dry_run=False, request_id=request["id"])["processed"], 0)
        self.assertEqual(Fraction(self.wallet.state("200")["balance"]), 250)
        with self.engine._transaction() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM wallet_ledger WHERE request_id=?", (request["id"],)).fetchone()[0], 1)

    def test_network_failure_is_retried_after_cooldown_and_never_credits_on_failure(self):
        request = self.pending()
        def unavailable(reference):
            raise receipts.ReceiptError("lookup_unavailable", "timeout")
        first = DepositWorker(self.wallet, lookup=unavailable).run_once(dry_run=False)
        self.assertFalse(first["results"][0]["credited"])
        self.assertEqual(self.wallet.state("200")["balance"], "0")
        worker = DepositWorker(self.wallet, lookup=lambda reference: fixtures.bank_fields(reference))
        self.assertEqual(worker.run_once(dry_run=False)["processed"], 0)
        with self.engine._transaction() as db:
            db.execute("UPDATE deposit_messages SET checked=? WHERE request_id=?", (time.time() - 61, request["id"]))
        self.assertTrue(worker.run_once(dry_run=False)["results"][0]["credited"])

    def test_mismatch_stays_pending_and_is_not_automatically_retried(self):
        self.pending()
        worker = DepositWorker(self.wallet, lookup=lambda reference: {**fixtures.bank_fields(reference), "receiver_name": "Wrong Receiver"})
        result = worker.run_once(dry_run=False)
        self.assertEqual(result["results"][0]["verification"], "review")
        self.assertEqual(self.wallet.state("200")["balance"], "0")
        with self.engine._transaction() as db:
            db.execute("UPDATE deposit_messages SET checked=?", (time.time() - 61,))
        self.assertEqual(worker.run_once(dry_run=False)["processed"], 0)

    def test_manual_and_trial_modes_do_not_auto_credit(self):
        self.pending()
        self.mode("manual")
        worker = DepositWorker(self.wallet, lookup=lambda reference: fixtures.bank_fields(reference))
        self.assertEqual(worker.run_once(dry_run=False)["processed"], 0)
        self.mode("check")
        result = worker.run_once(dry_run=False)
        self.assertEqual(result["results"][0]["verification"], "verified")
        self.assertFalse(result["results"][0]["credited"])
        self.assertEqual(self.wallet.state("200")["balance"], "0")

    def test_rejection_during_lookup_prevents_crediting(self):
        request = self.pending()
        def reject(reference):
            self.wallet.review("1234", request["id"], "reject", note="Local test rejection")
            return fixtures.bank_fields(reference)
        result = DepositWorker(self.wallet, lookup=reject).run_once(dry_run=False)
        self.assertEqual(result["results"][0]["status"], "rejected")
        self.assertEqual(self.wallet.state("200")["balance"], "0")

    def test_receiving_account_change_prevents_dry_run_success_and_real_credit(self):
        self.pending()
        def change(reference):
            self.wallet.update_members("1234", verification={"mode": "automatic", "recipient_phone": fixtures.RECEIVER,
                                                            "recipient_name": "Changed Receiver"})
            return fixtures.bank_fields(reference)
        result = DepositWorker(self.wallet, lookup=change).run_once()
        self.assertFalse(result["results"][0]["would_credit"])
        self.assertEqual(result["results"][0]["reason"], "settings_changed")
        self.assertEqual(self.wallet.state("200")["balance"], "0")

    def test_attempt_limit_is_respected(self):
        self.pending()
        with self.engine._transaction() as db:
            db.execute("UPDATE deposit_messages SET attempts=5")
        worker = DepositWorker(self.wallet, lookup=lambda reference: self.fail("Ineligible request reached bank"))
        self.assertEqual(worker.run_once(dry_run=False)["processed"], 0)
        self.assertEqual(self.wallet.state("200")["balance"], "0")

    def test_screenshot_requests_are_not_processed(self):
        from tests.test_wallet import RECEIPT
        self.mode("automatic")
        self.wallet.create("200", "deposit", "10", "worker-screenshot-key-001",
                           reference="SCREENSHOT-001", account="Test sender account", receipt=RECEIPT)
        worker = DepositWorker(self.wallet, lookup=lambda reference: self.fail("Screenshot reached automatic verifier"))
        self.assertEqual(worker.run_once(dry_run=False)["processed"], 0)

    def test_two_workers_do_not_duplicate_credit(self):
        self.pending()
        def run(_):
            return DepositWorker(self.wallet, lookup=lambda reference: fixtures.bank_fields(reference)).run_once(dry_run=False)
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(run, range(2)))
        self.assertEqual(self.wallet.state("200")["balance"], "250")
        with self.engine._transaction() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM wallet_ledger WHERE reason='deposit'").fetchone()[0], 1)

    def test_logs_do_not_expose_receipt_account_details(self):
        self.pending()
        output = json.dumps(DepositWorker(self.wallet, lookup=lambda reference: fixtures.bank_fields(reference)).run_once())
        for private in (fixtures.SENDER, fixtures.RECEIVER, "Sample Payer", "Sample Receiver", fixtures.REFERENCE):
            self.assertNotIn(private, output)

    def test_receipt_lookup_accepts_explicit_worker_timeout_without_changing_web_defaults(self):
        with patch("bingo.receipts._fetch_receipt_once", return_value=fixtures.bank_fields()) as fetch:
            receipts.fetch_receipt(fixtures.REFERENCE, timeout_seconds=120, budget_seconds=120)
        self.assertGreater(fetch.call_args.args[1], 119)
        self.assertLessEqual(fetch.call_args.args[1], 120)
        self.assertEqual(receipts.LOOKUP_TIMEOUT_SECONDS, 12)
        self.assertEqual(receipts.LOOKUP_BUDGET_SECONDS, 25)
        for bad in (0, -1, 121, True, "120", float("nan")):
            with self.subTest(timeout=bad), self.assertRaises(ValueError):
                receipts.fetch_receipt(fixtures.REFERENCE, timeout_seconds=bad)


if __name__ == "__main__":
    unittest.main()
