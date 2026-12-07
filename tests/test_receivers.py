from concurrent.futures import ThreadPoolExecutor
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from bingo.bot import reply_for
from bingo import receipts
from bingo.engine import Engine, GameError
from bingo.server import create_app
from bingo.wallet import Wallet
from tests import test_receipts as fixtures
from tests.test_reference_deposits import headers


SECOND = {"recipient_phone":"251933333333","recipient_name":"Second Receiver"}


class ReceiverRotationTests(unittest.TestCase):
    setUp = fixtures.MessageDepositTests.setUp
    make_settings = fixtures.MessageDepositTests.make_settings

    def configure(self, interval=2, mode="automatic", extra=None):
        rules={"mode":mode,"recipient_phone":fixtures.RECEIVER,"recipient_name":"Sample Receiver",
               "accounts":[dict(SECOND)] if extra is None else extra,"rotate_every":interval}
        self.wallet.update_members("1234",verification=rules)
        return rules

    def rotation(self):
        return self.wallet.members("1234")["receiver_rotation"]

    def submit(self, reference, account=None, uid="200"):
        fields=fixtures.bank_fields(reference)
        if account:
            fields.update(receiver_name=account["recipient_name"],receiver_phone=account["recipient_phone"])
        with patch("bingo.receipts.fetch_receipt",return_value=fields):
            return self.wallet.deposit_from_reference(uid,reference,None,"rotation-test-key-"+reference)

    def test_display_rotates_only_after_approvals_and_previous_accounts_still_verify(self):
        self.configure()
        self.assertIn(fixtures.RECEIVER,self.wallet.state("200")["instructions"])
        first=self.submit("TESTROTA1")
        self.assertEqual(self.rotation()["completed"],1)
        self.assertEqual(self.submit("TESTROTA1")["id"],first["id"])
        self.assertEqual(self.wallet.verify_deposit("200",first["id"])["status"],"approved")
        self.assertEqual(self.rotation()["completed"],1)
        self.submit("TESTROTA2",SECOND)
        self.assertEqual(self.rotation()["account"],SECOND)
        self.assertEqual(self.rotation()["completed"],0)
        self.assertIn(SECOND["recipient_phone"],Wallet(Engine(self.settings)).state("200")["instructions"])
        # A payment to the previously displayed destination is still valid.
        self.assertEqual(self.submit("TESTROTA3")["status"],"approved")
        self.assertEqual(self.rotation()["completed"],1)
        response=reply_for({"update_id":27001,"message":{"chat":{"id":200,"type":"private"},
                           "from":{"id":200},"text":"/deposit"}},self.settings,Engine(self.settings))
        self.assertIn(SECOND["recipient_phone"],response["text"])
        self.assertEqual(self.wallet.state("200")["balance"],"750")

    def test_failed_receipt_unavailable_duplicate_and_inspection_do_not_advance_counter(self):
        self.configure()
        first=self.submit("TESTSAFE1")
        before=self.rotation()
        invalid={"recipient_name":"Unknown Receiver","recipient_phone":"251944444444"}
        self.assertEqual(self.submit("TESTSAFE2",invalid)["status"],"pending")
        with patch("bingo.receipts.fetch_receipt",side_effect=receipts.ReceiptError("lookup_unavailable")):
            with self.assertRaises(GameError):self.submit_unmocked("TESTSAFE3")
        with self.assertRaises(GameError):self.submit("TESTSAFE1",uid="300")
        with patch("bingo.receipts.fetch_receipt",return_value=fixtures.bank_fields("TESTSAFE1")):
            self.assertTrue(self.wallet.inspect_deposit("1234",first["id"])["read_only"])
        self.assertEqual(self.rotation(),before)

    def submit_unmocked(self, reference):
        return self.wallet.deposit_from_reference("200",reference,None,"rotation-test-key-"+reference)

    def test_manual_and_trial_deposits_count_once_when_staff_approve(self):
        for index,mode in enumerate(("manual","check")):
            self.configure(mode=mode)
            request=self.submit(f"TESTMAN{index}1")
            before=self.rotation()["completed"]
            self.assertEqual(request["status"],"pending")
            self.wallet.review("1234",request["id"],"approve",verified=True)
            after=self.rotation()
            self.wallet.review("1234",request["id"],"approve",verified=True)
            self.assertEqual(self.rotation(),after)
            self.assertEqual(after["completed"],(before+1)%2)

    def test_concurrent_approvals_keep_one_counter_increment_and_credit_per_deposit(self):
        self.configure(interval=1)
        def bank(reference):return fixtures.bank_fields(reference)
        with patch("bingo.receipts.fetch_receipt",side_effect=bank):
            with ThreadPoolExecutor(max_workers=2) as pool:
                results=list(pool.map(self.submit_unmocked,("TESTCONC1","TESTCONC2")))
        self.assertTrue(all(r["status"]=="approved" for r in results))
        self.assertEqual(self.rotation()["completed"],0)
        self.assertEqual(self.rotation()["account"]["recipient_phone"],fixtures.RECEIVER)
        self.assertEqual(self.wallet.state("200")["balance"],"500")

    def test_receipt_must_match_one_complete_account_and_all_payment_checks(self):
        self.configure()
        changes=({"receiver_name":"Sample Receiver","receiver_phone":SECOND["recipient_phone"]},
                 {"status":"Pending"},{"date":"01/01/2020 00:00:00"},{"amount":"250 USD"})
        for index,change in enumerate(changes):
            reference=f"TESTPAIR{index}1"
            fields={**fixtures.bank_fields(reference),"receiver_name":SECOND["recipient_name"],
                    "receiver_phone":SECOND["recipient_phone"],**change}
            with patch("bingo.receipts.fetch_receipt",return_value=fields):
                if "amount" in change:
                    with self.assertRaises(GameError):self.submit_unmocked(reference)
                else:self.assertEqual(self.submit_unmocked(reference)["status"],"pending")
        self.assertEqual(self.rotation()["completed"],0)
        self.assertEqual(self.wallet.state("200")["balance"],"0")

    def test_settings_edits_preserve_progress_and_removed_selection_moves_to_remaining_account(self):
        rules=self.configure()
        self.submit("TESTEDIT1")
        self.wallet.update_members("1234",verification=rules)
        self.assertEqual(self.rotation()["completed"],1)
        self.submit("TESTEDIT2")
        self.assertEqual(self.rotation()["account"],SECOND)
        rules["accounts"]=[]
        self.wallet.update_members("1234",verification=rules)
        self.assertEqual(self.rotation()["account"]["recipient_phone"],fixtures.RECEIVER)
        self.assertEqual(self.rotation()["completed"],0)
        self.assertIn(fixtures.RECEIVER,self.wallet.state("200")["instructions"])
        self.assertEqual(self.submit("TESTEDIT3",SECOND)["status"],"pending")

    def test_config_change_during_lookup_prevents_credit_and_rotation(self):
        self.configure()
        def fetch(reference):
            self.configure(interval=3)
            return fixtures.bank_fields(reference)
        # create() stores an existing amount first; lookup happens in verify_deposit().
        with patch("bingo.receipts.fetch_receipt",side_effect=fetch):
            request=self.wallet.create("200","deposit","250","rotation-settings-test1",message="TESTCHANGE1")
        self.assertEqual(request["verification_reason"],"settings_changed")
        self.assertEqual(self.rotation()["completed"],0)
        self.assertEqual(self.wallet.state("200")["balance"],"0")

    def test_owner_api_validates_pool_interval_and_permissions(self):
        rules=self.configure()
        self.wallet.update_members("1234",member="300")
        with TestClient(create_app(self.settings)) as client:
            self.assertEqual(client.get("/api/owner/settings",headers=headers(300)).status_code,403)
            self.assertEqual(client.put("/api/owner/settings",headers=headers(300),json={"verification":rules}).status_code,403)
            self.assertEqual(client.put("/api/owner/settings",headers=headers(1234),json={"verification":rules}).status_code,200)
            for changes in ({"rotate_every":0},{"rotate_every":True},{"rotate_every":2.5},
                            {"accounts":[{"recipient_phone":fixtures.RECEIVER,"recipient_name":"Another Name"}]},
                            {"accounts":[{"recipient_phone":"251922232222","recipient_name":"Sample Receiver"}]},
                            {"accounts":[{"recipient_phone":"not a phone","recipient_name":"Invalid"}]},
                            {"accounts":[dict(SECOND)]*20}):
                with self.subTest(changes=changes):
                    result=client.put("/api/owner/settings",headers=headers(1234),json={"verification":{**rules,**changes}})
                    self.assertGreaterEqual(result.status_code,400)
            # Pool details are private; the player receives just deposit instructions.
            state=client.get("/api/wallet",headers=headers(200)).json()
            self.assertNotIn("accounts",state);self.assertNotIn("receiver_rotation",state)

    def test_legacy_single_account_needs_no_migration_or_setting_change(self):
        legacy={"mode":"automatic","recipient_phone":fixtures.RECEIVER,"recipient_name":"Sample Receiver"}
        self.wallet.update_members("1234",verification=legacy)
        self.assertEqual(self.wallet.members("1234")["verification"],legacy)
        self.assertEqual(self.submit("TESTOLD11")["status"],"approved")
        self.assertEqual(self.rotation()["account_count"],1)


if __name__=="__main__":unittest.main()
