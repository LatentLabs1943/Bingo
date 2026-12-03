from dataclasses import replace
from datetime import datetime
from email.message import Message
import io
import json
import time
import unittest
from unittest.mock import patch
from urllib.error import URLError

from fastapi.testclient import TestClient

from bingo import links, receipts
from bingo.config import Settings
from bingo.engine import Engine, GameError
from bingo.server import create_app
from bingo.bot import reply_for
from bingo.wallet import Wallet
from tests import test_receipts as fixtures
from tests.test_reference_deposits import headers

KEY = "vk_live_UNIT_TEST_ONLY_not_a_real_key"


def envelope(reference=fixtures.REFERENCE):
    bank = fixtures.bank_fields(reference)
    return {"ok": True, "providerKey": "telebirr", "resolvedUrl": receipts.receipt_url(reference),
            "httpStatus": 200, "cached": False,
            "receipt": {"source": "telebirr-html", **{source:bank[field] for field,source in links.FIELDS.items()},
                        "serviceFee": "1.74 Birr", "serviceFeeVAT": "0.26 Birr", "totalPaidAmount": "252 Birr"}}


class Response(io.BytesIO):
    def __init__(self, data, status=200):
        super().__init__(json.dumps(data).encode())
        self.code = status
        self.headers = Message()
        self.headers["Content-Type"] = "application/json; charset=utf-8"


class LinksClientTests(unittest.TestCase):
    def test_authenticated_fixed_host_lookup_uses_only_reference_and_settled_amount(self):
        with patch("bingo.links.build_opener") as factory:
            factory.return_value.open.return_value = Response(envelope())
            result = links.fetch_receipt(fixtures.REFERENCE, KEY)
            request = factory.return_value.open.call_args.args[0]
            self.assertEqual(request.full_url, "https://links.et/api/verify")
            self.assertEqual(request.get_header("X-api-key"), KEY)
            self.assertEqual(json.loads(request.data), {"reference":fixtures.REFERENCE,"waitMs":3000})
            self.assertTrue(request.get_header("Idempotency-key"))
            self.assertTrue(any(isinstance(h,receipts._NoRedirect) for h in factory.call_args.args))
        self.assertEqual(result["provider"], "links.et")
        self.assertEqual(receipts.settled_amount(result), "250.00")
        self.assertEqual(result["receiver_name"], "Sample Receiver")

    def test_pending_request_polls_only_fixed_host_and_keeps_same_request_id(self):
        remote = "12345678-1234-1234-1234-123456789abc"
        pending = {"requestId":remote,"statusUrl":"https://untrusted.invalid/collect-key"}
        with patch("bingo.links.build_opener") as factory, patch("bingo.links.time.sleep"):
            factory.return_value.open.side_effect = [Response(pending,202),Response(envelope())]
            links.fetch_receipt(fixtures.REFERENCE,KEY)
        urls = [c.args[0].full_url for c in factory.return_value.open.call_args_list]
        self.assertEqual(urls,["https://links.et/api/verify","https://links.et/api/verify/"+remote])

    def test_pending_deadline_and_invalid_request_ids_fail_without_creditable_data(self):
        pending = {"requestId":"12345678-1234-1234-1234-123456789abc"}
        with patch("bingo.links._request",return_value=(202,pending)), patch("bingo.links.time.monotonic",side_effect=[0,31]):
            with self.assertRaises(receipts.ReceiptError) as error:
                links.fetch_receipt(fixtures.REFERENCE,KEY)
        self.assertEqual(error.exception.detail,"links_timeout")
        with patch("bingo.links._request",return_value=(202,{"requestId":"../../credentials"})) as request:
            with self.assertRaises(receipts.ReceiptError):
                links.fetch_receipt(fixtures.REFERENCE,KEY)
            self.assertEqual(request.call_count,1)

    def test_auth_quota_and_network_errors_never_expose_keys_or_private_messages(self):
        for status,code,detail in ((401,"invalid_key","links_authentication"),
                                   (429,"quota_exceeded","links_quota_exceeded"),
                                   (429,"rate_limited","links_rate_limited"),
                                   (400,"invalid_request","links_invalid_request"),
                                   (502,None,"links_upstream_unavailable")):
            with self.subTest(status=status,code=code), patch("bingo.links._request",return_value=(status,{"error":{"code":code,"message":KEY}})):
                with self.assertRaises(receipts.ReceiptError) as error:
                    links.fetch_receipt(fixtures.REFERENCE,KEY)
                self.assertEqual(error.exception.detail,detail)
                self.assertNotIn(KEY,str(error.exception))
        with patch("bingo.links.build_opener") as factory:
            factory.return_value.open.side_effect = URLError(KEY)
            with self.assertRaises(receipts.ReceiptError) as error:
                links.fetch_receipt(fixtures.REFERENCE,KEY)
            self.assertEqual(error.exception.detail,"links_network_connection")
            self.assertNotIn(KEY,str(error.exception))

    def test_wrong_source_missing_amount_or_malformed_fields_are_rejected(self):
        variants = []
        for field,value in (("providerKey","cbe"),("resolvedUrl","https://untrusted.invalid/receipt"),("httpStatus",502),("ok",False)):
            data=envelope(); data[field]=value; variants.append(data)
        for field,value in (("source","decoded-qr"),("settledAmount",None),("settledAmount",""),("settledAmount","250 USD"),("receiptNo","OTHERREF1"),("paymentDate",None)):
            data=envelope(); data["receipt"][field]=value; variants.append(data)
        for data in variants:
            with self.subTest(data=data), self.assertRaises(receipts.ReceiptError):
                links.normalize(data,fixtures.REFERENCE)

    def test_oversized_or_non_json_responses_are_not_receipts(self):
        for body in (Response("x"*(receipts.MAX_BYTES+1)),Response(envelope())):
            if len(body.getvalue()) <= receipts.MAX_BYTES:
                body.headers.replace_header("Content-Type","text/html")
            with patch("bingo.links.build_opener") as factory:
                factory.return_value.open.return_value=body
                with self.assertRaises(receipts.ReceiptError):
                    links.fetch_receipt(fixtures.REFERENCE,KEY)

    def test_invalid_reference_or_configuration_never_sends_a_key(self):
        with patch("bingo.links.build_opener") as factory:
            for reference,key in (("../../secret",KEY),(fixtures.REFERENCE,""),(fixtures.REFERENCE,KEY+"\nheader")):
                with self.assertRaises(receipts.ReceiptError):
                    links.fetch_receipt(reference,key)
            factory.assert_not_called()
        with self.assertRaises(ValueError):
            Settings(receipt_provider="links")
        self.assertNotIn(KEY,repr(Settings(receipt_provider="links",links_api_key=KEY)))


class LinksDepositTests(unittest.TestCase):
    setUp = fixtures.MessageDepositTests.setUp
    mode = fixtures.MessageDepositTests.mode

    def make_settings(self,path):
        return replace(fixtures.MessageDepositTests.make_settings(self,path),receipt_provider="links",links_api_key=KEY)

    def submit(self,uid="200",reference=fixtures.REFERENCE,key="links-deposit-key-001"):
        return self.wallet.deposit_from_reference(uid,reference,fixtures.SENDER,key)

    def test_real_deposit_path_credits_net_amount_once_and_never_calls_direct_host(self):
        self.mode("automatic")
        with patch("bingo.links._request",return_value=(200,envelope())) as api, patch("bingo.receipts.fetch_receipt") as direct:
            request=self.submit()
            self.assertEqual(self.submit()["id"],request["id"])
            self.assertEqual(api.call_count,1)
            direct.assert_not_called()
        self.assertEqual(request["status"],"approved")
        self.assertEqual(self.wallet.state("200")["balance"],"250")
        with self.engine._transaction() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM wallet_ledger WHERE request_id=?",(request["id"],)).fetchone()[0],1)

    def test_provider_success_flags_do_not_override_wrong_receiving_or_payment_details(self):
        self.mode("automatic")
        for index,(field,value) in enumerate((("creditedPartyName","Other Receiver"),("payerTelebirrNo","2519****9999"),
                                               ("transactionStatus","Pending"),("paymentDate","01-01-2020 00:00:00"))):
            reference=f"TESTLINK{index}1"
            data=envelope(reference); data["receipt"][field]=value
            data["receiverCheck"]={"match":True}; data["history"]={"checkedBefore":False}
            with patch("bingo.links._request",return_value=(200,data)):
                result=self.submit(reference=reference,key=f"links-mismatch-key-{index}")
            self.assertEqual(result["status"],"pending")
            self.assertEqual(result["verification"],"review")
        self.assertEqual(self.wallet.state("200")["balance"],"0")

    def test_provider_failure_does_not_invent_an_amount_or_fall_back_to_direct(self):
        self.mode("automatic")
        with patch("bingo.links._request",return_value=(429,{"error":{"code":"quota_exceeded"}})), patch("bingo.receipts.fetch_receipt") as direct:
            with self.assertRaises(GameError) as error:
                self.submit()
            self.assertEqual(error.exception.code,"receipt_unavailable")
            direct.assert_not_called()
        self.assertEqual(self.wallet.state("200")["requests"],[])
        self.assertEqual(self.wallet.state("200")["balance"],"0")

    def test_live_owner_inspection_fetches_links_without_recrediting_approved_deposit(self):
        self.mode("automatic")
        with patch("bingo.links._request",return_value=(200,envelope())):
            request=self.submit()
            before=self.wallet.state("200")
            with TestClient(create_app(self.settings)) as client:
                response=client.get(f"/api/owner/funding/{request['id']}/inspect",headers=headers(1234))
            self.assertEqual(response.status_code,200)
            self.assertEqual(response.json()["bank_report"]["receipt"]["provider"],"links.et")
            self.assertTrue(response.json()["read_only"])
            self.assertEqual(self.wallet.state("200"),before)

    def test_public_and_owner_api_responses_never_expose_the_provider_key(self):
        with TestClient(create_app(self.settings)) as client:
            for path,auth in (("/api/config",{}),("/api/owner/settings",headers(1234)),("/api/wallet",headers(200))):
                response=client.get(path,headers=auth)
                self.assertEqual(response.status_code,200)
                self.assertNotIn(KEY,response.text)

    def age_test(self, **changes):
        now = time.time()
        paid = int(now - 3*86400)
        test = {"reference":fixtures.REFERENCE, "user_id":"200", "amount":"250", "paid_at":paid,
                "created":now, "expires":now+1800, "authorized_by":self.settings.owner_telegram_id}
        test.update(changes)
        with self.engine._transaction() as db:
            db.execute("INSERT INTO metadata(key,value) VALUES ('receipt_age_test',?) ON CONFLICT (key) DO UPDATE SET value=excluded.value",
                       (json.dumps(test),))
        bank = envelope()
        bank["receipt"]["paymentDate"] = datetime.fromtimestamp(paid,receipts.EAT).strftime("%d-%m-%Y %H:%M:%S")
        return bank, test

    def test_old_receipt_exception_credits_once_and_is_consumed_with_an_audit_record(self):
        self.mode("automatic")
        bank, test = self.age_test()
        with patch("bingo.links._request",return_value=(200,bank)):
            request = self.submit()
            self.assertEqual(request["status"],"approved")
            self.assertEqual(self.submit()["id"],request["id"])
            with self.assertRaises(GameError) as error:
                self.submit(key="another-receipt-test-key")
            self.assertEqual(error.exception.code,"duplicate_transfer")
        self.assertEqual(self.wallet.state("200")["balance"],"250")
        with self.engine._transaction() as db:
            self.assertIsNone(db.execute("SELECT value FROM metadata WHERE key='receipt_age_test'").fetchone())
            self.assertEqual(db.execute("SELECT COUNT(*) FROM owner_events WHERE action='receipt_age_test_used'").fetchone()[0],1)
            self.assertTrue(json.loads(db.execute("SELECT report FROM deposit_messages WHERE request_id=?",(request["id"],)).fetchone()[0])["receipt_age_test"])

    def test_old_receipt_exception_is_scoped_and_expiring(self):
        self.mode("automatic")
        for i,changes in enumerate(({"user_id":"1234"},{"reference":"OTHERREF1"},{"amount":"10"},
                                     {"authorized_by":"200"},{"expires":time.time()-1},
                                     {"expires":time.time()+7200},{"paid_at":1})):
            with self.subTest(changes=changes):
                # Separate references let each rejected request retain its evidence.
                reference=f"OLDTEST{i}1"
                bank,test=self.age_test(reference=reference,**{k:v for k,v in changes.items() if k!='reference'})
                if 'reference' in changes:
                    with self.engine._transaction() as db:
                        test['reference']=changes['reference']
                        db.execute("UPDATE metadata SET value=? WHERE key='receipt_age_test'",(json.dumps(test),))
                bank['receipt']['receiptNo']=reference
                bank['resolvedUrl']=receipts.receipt_url(reference)
                with patch("bingo.links._request",return_value=(200,bank)):
                    request=self.submit(reference=reference,key=f"old-receipt-scope-{i:03d}")
                self.assertEqual(request["status"],"pending")
                self.assertEqual(request["verification_reason"],"payment_date_outside_window")
                with self.engine._transaction() as db:
                    db.execute("UPDATE money_requests SET status='rejected' WHERE id=?",(request['id'],))
        self.assertEqual(self.wallet.state("200")["balance"],"0")

    def test_old_receipt_exception_keeps_all_other_checks_and_future_date_limit(self):
        self.mode("automatic")
        bank,test=self.age_test()
        bank['receipt']['creditedPartyName']='Wrong Receiver'
        with patch("bingo.links._request",return_value=(200,bank)):
            request=self.submit()
        self.assertEqual(request["verification_reason"],"recipient_mismatch")
        self.assertEqual(self.wallet.state("200")["balance"],"0")
        with self.engine._transaction() as db:
            self.assertIsNotNone(db.execute("SELECT value FROM metadata WHERE key='receipt_age_test'").fetchone())
        future=int(time.time()+3600)
        fields=fixtures.bank_fields()
        fields['date']=datetime.fromtimestamp(future,receipts.EAT).strftime("%d-%m-%Y %H:%M:%S")
        with self.assertRaisesRegex(receipts.ReceiptError,"payment_date_outside_window"):
            receipts.check_receipt(fields,fixtures.REFERENCE,"250",fixtures.SENDER,
                                   {"recipient_name":"Sample Receiver","recipient_phone":fixtures.RECEIVER},
                                   time.time(),allowed_old_payment_at=future)

    def test_exception_expiring_during_lookup_cannot_credit(self):
        self.mode("automatic")
        bank,test=self.age_test()
        check_receipt=receipts.check_receipt
        def expire_after_bank_checks(*args, **kwargs):
            result=check_receipt(*args, **kwargs)
            with self.engine._transaction() as db:
                test['expires']=time.time()-1
                db.execute("UPDATE metadata SET value=? WHERE key='receipt_age_test'",(json.dumps(test),))
            return result
        with patch("bingo.links._request",return_value=(200,bank)), patch("bingo.wallet.receipts.check_receipt",side_effect=expire_after_bank_checks):
            request=self.submit()
        self.assertEqual(request["verification_reason"],"receipt_test_expired")
        self.assertEqual(self.wallet.state("200")["balance"],"0")

    def test_saved_payer_api_requires_no_phone_only_for_the_scoped_test(self):
        self.mode("automatic")
        bank,test=self.age_test(sender_phone=fixtures.SENDER)
        state=self.wallet.state("200")
        self.assertEqual(state['receipt_test']['reference'],fixtures.REFERENCE)
        self.assertNotIn(fixtures.SENDER,json.dumps(state))
        self.assertIsNone(self.wallet.state("300").get('receipt_test'))
        body={"message":fixtures.REFERENCE,"key":"saved-payer-test-key-001"}
        with TestClient(create_app(self.settings)) as client, patch("bingo.links._request",return_value=(200,bank)) as lookup:
            self.assertEqual(client.post('/api/wallet/deposits',headers=headers(300),json=body).status_code,409)
            self.assertEqual(client.post('/api/wallet/deposits',headers=headers(200),json={**body,'message':'OTHERREF1'}).status_code,409)
            lookup.assert_not_called()
            result=client.post('/api/wallet/deposits',headers=headers(200),json=body)
            self.assertEqual(result.status_code,200)
            self.assertEqual(result.json()['status'],'approved')
            self.assertEqual(client.post('/api/wallet/deposits',headers=headers(200),json=body).json()['id'],result.json()['id'])
        self.assertEqual(self.wallet.state('200')['balance'],'250')
        self.assertIsNone(self.wallet.state('200').get('receipt_test'))
        with self.assertRaises(GameError):
            self.wallet.deposit_from_reference('200','NEWTESTREF1',None,'normal-deposit-needs-phone')

    def test_saved_payer_chat_asks_only_for_the_exact_reference(self):
        self.mode("automatic")
        bank,test=self.age_test(sender_phone=fixtures.SENDER)
        def send(text,index,uid=200):
            return reply_for({'update_id':index,'message':{'chat':{'id':uid,'type':'private'},'from':{'id':uid},'text':text}},self.settings,Engine(self.settings))
        prompt=send('/deposit',21001)
        self.assertIn('do not need to enter it',prompt['text'])
        self.assertNotIn(fixtures.SENDER,prompt['text'])
        self.assertIn("sender's full Telebirr phone",send('/deposit',21002,300)['text'])
        with patch("bingo.links._request",return_value=(200,bank)) as lookup:
            self.assertIn('only for',send('OTHERREF1',21003)['text'])
            lookup.assert_not_called()
            credited=send(fixtures.REFERENCE,21004)
            self.assertIn('credited: 250.00',credited['text'])
            self.assertEqual(send(fixtures.REFERENCE,21004),credited)
        self.assertEqual(self.wallet.state('200')['balance'],'250')
        self.assertIn("sender's full Telebirr phone",send('/deposit',21005)['text'])

    def test_expired_saved_payer_test_does_not_skip_phone(self):
        self.mode("automatic")
        self.age_test(sender_phone=fixtures.SENDER,expires=time.time()-1)
        self.assertIsNone(self.wallet.state('200').get('receipt_test'))
        with patch('bingo.links._request') as lookup, self.assertRaises(GameError):
            self.wallet.deposit_from_reference('200',fixtures.REFERENCE,None,'expired-saved-payer-test')
        lookup.assert_not_called()


if __name__=="__main__":
    unittest.main()
