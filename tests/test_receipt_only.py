import json
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from bingo import receipts
from bingo.bot import configure_bot,reply_for
from bingo.engine import Engine,GameError
from bingo.server import create_app
from tests import test_receipts,test_telegram_menu
from tests.test_reference_deposits import headers


class ReceiptOnlyTests(unittest.TestCase):
    setUp=test_receipts.MessageDepositTests.setUp
    make_settings=test_receipts.MessageDepositTests.make_settings
    mode=test_receipts.MessageDepositTests.mode

    def test_no_payer_phone_or_name_is_required_and_legacy_phone_is_ignored(self):
        self.mode('automatic')
        for index,payer in enumerate(({}, {'payer_phone':'2519****9999','payer_name':'Different Payer'})):
            reference=f'TESTNONE{index}1'
            bank={k:v for k,v in test_receipts.bank_fields(reference).items() if k not in ('payer_phone','payer_name')}
            bank.update(payer)
            with TestClient(create_app(self.settings)) as client,patch('bingo.receipts.fetch_receipt',return_value=bank):
                body={'message':reference,'key':f'receipt-only-test-{index}','sender_phone':'not a phone'}
                result=client.post('/api/wallet/deposits',headers=headers(200),json=body)
                self.assertEqual(result.status_code,200);self.assertEqual(result.json()['status'],'approved')
                self.assertEqual(client.post('/api/wallet/deposits',headers=headers(200),json={**body,'sender_phone':None}).json()['id'],result.json()['id'])
        self.assertEqual(self.wallet.state('200')['balance'],'500')
        self.assertIsNone(self.wallet.state('200')['payout_account'])
        with self.engine._transaction() as db:
            self.assertTrue(all(r[0]=='' for r in db.execute('SELECT sender_phone FROM deposit_messages').fetchall()))

    def test_withdrawal_uses_explicit_destination_and_freezes_it_with_one_hold(self):
        self.mode('automatic')
        with patch('bingo.receipts.fetch_receipt',return_value=test_receipts.bank_fields()):
            self.wallet.deposit_from_reference('200',test_receipts.REFERENCE,None,'phone-free-credit-test')
        with self.assertRaises(GameError):self.wallet.create('200','withdrawal','10','missing-payout-key-001')
        with TestClient(create_app(self.settings)) as client:
            body={'amount':'10','key':'explicit-payout-key-001','account':'Telebirr 0912345678, Example Holder'}
            first=client.post('/api/wallet/withdrawals',headers=headers(200),json=body)
            self.assertEqual(first.status_code,200);self.assertEqual(first.json()['account'],body['account'])
            self.assertEqual(client.post('/api/wallet/withdrawals',headers=headers(200),json=body).json()['id'],first.json()['id'])
            self.assertEqual(client.post('/api/wallet/withdrawals',headers=headers(200),json={**body,'account':'Other bank account 999999'}).status_code,409)
            self.assertEqual(client.put('/api/profile',headers=headers(200),json={'phone':'0999999999'}).status_code,200)
        self.assertEqual(self.wallet.state('200')['balance'],'240')
        self.assertEqual(self.wallet.state('200')['held'],'10')
        self.assertEqual(self.wallet.state('200')['requests'][0]['account'],body['account'])

    def test_chat_receipt_submission_survives_restart_and_duplicate_delivery(self):
        self.mode('automatic')
        def send(text,index):
            return reply_for({'update_id':index,'message':{'chat':{'id':200,'type':'private'},'from':{'id':200},'text':text}},self.settings,Engine(self.settings))
        first=send('/deposit',17001)
        self.assertIn('transaction ID',first['text']);self.assertNotIn("sender's",first['text'])
        with patch('bingo.receipts.fetch_receipt',return_value=test_receipts.bank_fields()) as fetch:
            credited=send(test_receipts.REFERENCE,17002)
            self.assertIn('credited: 250.00',credited['text'])
            self.assertEqual(send(test_receipts.REFERENCE,17002),credited)
            self.assertEqual(fetch.call_count,1)
        self.assertEqual(self.wallet.state('200')['balance'],'250')

    def test_chat_language_choice_persists_and_new_menu_reaches_all_pages(self):
        response=reply_for(test_telegram_menu.callback('am',update_id=18001),self.settings,self.engine)
        self.assertIn('አማርኛ',response['text'])
        response=reply_for(test_telegram_menu.callback('deposit',update_id=18002),self.settings,Engine(self.settings))
        self.assertIn('በቴሌብር',response['text'])
        english=reply_for(test_telegram_menu.callback('en',update_id=18003),self.settings,self.engine)
        self.assertIn('English',english['text'])
        menu=json.dumps(english['reply_markup'])
        for page in ('game','wallet','history','profile'):self.assertIn('#'+page,menu)

    def test_old_phone_draft_asks_for_receipt_without_checking_phone_as_reference(self):
        def update(text,index):
            return {'update_id':index,'message':{'chat':{'id':200,'type':'private'},'from':{'id':200},'text':text}}
        reply_for(update('/deposit',19001),self.settings,self.engine)
        with self.engine._transaction() as db:
            db.execute("UPDATE deposit_chats SET step='phone',sender_phone='251911111111' WHERE user_id='200'")
        with patch('bingo.receipts.fetch_receipt') as fetch:
            response=reply_for(update('0911111111',19002),self.settings,self.engine)
            self.assertIn('transaction ID',response['text'])
            fetch.assert_not_called()
        with self.engine._transaction() as db:
            draft=db.execute("SELECT step,sender_phone FROM deposit_chats WHERE user_id='200'").fetchone()
        self.assertEqual(draft['step'],'message');self.assertIsNone(draft['sender_phone'])

    def test_bot_configuration_has_intro_descriptions_and_page_commands(self):
        with patch('bingo.bot.telegram',return_value=True) as send:configure_bot(self.settings)
        commands=next(call.args[2]['commands'] for call in send.call_args_list if call.args[1]=='setMyCommands')
        self.assertTrue({'wallet','history','profile','language','cancel'}<={c['command'] for c in commands})
        for call in send.call_args_list:
            if call.args[1]=='setMyDescription':self.assertLessEqual(len(call.args[2]['description']),512)
            if call.args[1]=='setMyShortDescription':self.assertLessEqual(len(call.args[2]['short_description']),120)


if __name__=='__main__':unittest.main()
