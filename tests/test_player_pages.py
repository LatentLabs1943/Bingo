from fractions import Fraction
import json
import unittest

from fastapi.testclient import TestClient

from bingo.engine import GameError
from bingo.server import create_app
from bingo.wallet import Wallet, change_balance
from tests import test_stakes
from tests.test_reference_deposits import headers


class PlayerPageTests(unittest.TestCase):
    setUp = test_stakes.StakeRoomTests.setUp
    make_settings = test_stakes.StakeRoomTests.make_settings
    state = test_stakes.StakeRoomTests.state
    reserve = test_stakes.StakeRoomTests.reserve

    def deposit(self, uid, index=0):
        wallet=Wallet(self.engine)
        request=wallet.create(uid,'deposit','1',f'page-history-key-{uid}-{index:04d}',
                              reference=f'PAGE_{uid}_{index:04d}',account='Sample sender account 123456',
                              receipt='data:image/png;base64,iVBORw0KGgo=')
        return wallet.review('1234',request['id'],'approve',verified=True)

    def test_game_history_returns_only_own_cards_and_prize(self):
        self.reserve()
        self.reserve('300',card=2)
        with self.engine._transaction() as db:
            game=self.engine._game(db)
            game.update(phase='finished',reason='bingo',winners=[{'user_id':'200','name':'Private name','cards':[1],'share':'16'}])
            self.engine._save(db,game)
        value=self.engine.game_history('200')
        self.assertEqual(value['items'][0]['card_ids'],[1])
        self.assertEqual(value['items'][0]['prize'],'16')
        self.assertEqual(value['items'][0]['entry_total'],'10')
        self.assertEqual(value['items'][0]['outcome'],'won')
        self.assertEqual(self.engine.game_history('300')['items'][0]['outcome'],'lost')
        self.assertNotIn('Private name',json.dumps(value))
        self.assertNotIn('house_fee',json.dumps(value))
        self.assertEqual(self.engine.game_history('1234')['items'],[])

    def test_game_history_has_stable_pages_and_private_cursors(self):
        with self.engine._transaction() as db:
            base=self.engine._game(db)
            for i in range(25):
                game={**base,'id':f'{i+1:032x}','phase':'finished','reason':'no_marked_winner'}
                db.execute('INSERT INTO rounds(id,created,data) VALUES (?,?,?)',(game['id'],self.now,json.dumps(game)))
                db.execute('INSERT INTO entries(round_id,card_id,user_id) VALUES (?,1,?)',(game['id'],'200'))
        first=self.engine.game_history('200');second=self.engine.game_history('200',first['next_cursor'])
        self.assertEqual((len(first['items']),len(second['items'])),(20,5))
        self.assertEqual(len({r['id'] for r in first['items']+second['items']}),25)
        self.assertIsNone(second['next_cursor'])
        self.assertEqual(first['items'][0]['refund'],'10')
        with self.assertRaises(GameError):self.engine.game_history('300',first['next_cursor'])

    def test_transfer_history_paginates_and_omits_receipts(self):
        wallet=Wallet(self.engine)
        for i in range(25):self.deposit('200',i)
        outsider=self.deposit('300')
        first=wallet.history('200','transfers');second=wallet.history('200','transfers',first['next_cursor'])
        self.assertEqual((len(first['items']),len(second['items'])),(20,5))
        self.assertEqual(len({r['id'] for r in first['items']+second['items']}),25)
        self.assertTrue(all(r['user_id']=='200' for r in first['items']+second['items']))
        self.assertNotIn('data:image',json.dumps(first))
        self.assertNotIn('receipt',first['items'][0])
        with self.assertRaises(GameError):wallet.history('200','transfers',outsider['id'])

    def test_activity_history_is_private_exact_and_read_only(self):
        wallet=Wallet(self.engine)
        with self.engine._transaction() as db:
            for _ in range(25):change_balance(db,'200',Fraction(1,3),'prize',self.now)
            other=db.execute("SELECT id FROM wallet_ledger WHERE user_id='300'").fetchone()[0]
        balance=wallet.state('200')['balance']
        first=wallet.history('200','activity');second=wallet.history('200','activity',first['next_cursor'])
        self.assertEqual((len(first['items']),len(second['items'])),(20,6))
        self.assertEqual(first['items'][0]['amount'],'1/3')
        self.assertEqual(wallet.state('200')['balance'],balance)
        for cursor in (str(other),'0','not-a-cursor','9999999999999999999'):
            with self.subTest(cursor=cursor),self.assertRaises(GameError):wallet.history('200','activity',cursor)

    def test_profile_edit_does_not_change_a_verified_payout_account(self):
        self.deposit('200')
        wallet=Wallet(self.engine);before=wallet.state('200')
        with TestClient(create_app(self.settings)) as client:
            response=client.put('/api/profile',headers=headers(200),json={'phone':'0944444444'})
            self.assertEqual(response.status_code,200)
            self.assertEqual(response.json()['phone'],'251944444444')
            self.assertEqual(client.get('/api/profile',headers=headers(300)).json()['phone'],'')
            self.assertEqual(client.put('/api/profile',headers=headers(200),json={'phone':'0000000000'}).status_code,409)
        after=wallet.state('200')
        self.assertEqual(after['payout_account'],before['payout_account'])
        self.assertEqual(after['balance'],before['balance'])
        self.assertEqual(after['requests'],before['requests'])

    def test_history_endpoints_require_identity_and_cannot_target_another_account(self):
        self.reserve();other=self.deposit('300')
        with TestClient(create_app(self.settings)) as client:
            for category in ('games','transfers','activity'):
                path='/api/history/'+category
                self.assertEqual(client.get(path).status_code,401)
                response=client.get(path+'?user_id=300',headers=headers(200))
                self.assertEqual(response.status_code,200)
                self.assertNotIn(other['reference'],response.text)
            self.assertEqual(client.get('/api/history/games?before=missing',headers=headers(200)).status_code,409)
            self.assertEqual(client.get('/api/history/activity?before=9999999999999999999',headers=headers(200)).status_code,409)
            self.assertEqual(client.get('/api/history/games?before='+'x'*65,headers=headers(200)).status_code,422)


if __name__=='__main__':unittest.main()
