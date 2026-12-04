from dataclasses import replace
from concurrent.futures import ThreadPoolExecutor
from fractions import Fraction
import json
from pathlib import Path
import tempfile
import time
import unittest

from fastapi.testclient import TestClient

from bingo.bot import reply_for
from bingo.config import Settings
from bingo.engine import Engine, GameError
from bingo.server import create_app
from bingo.wallet import Wallet, change_balance
from tests.test_api import TOKEN
from tests.test_reference_deposits import headers


class StakeRoomTests(unittest.TestCase):
    def make_settings(self, path):
        return Settings(database_path=path,demo_mode=False,bot_token=TOKEN,owner_telegram_id="1234",
                        funds_mode="manual",seat_limit=4,min_players=1,webapp_url="https://bingo.example.test",
                        webhook_secret="test_secret_"+"x"*32,deposit_instructions="Telebirr: Sample Receiver, 0922222222")

    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.settings=self.make_settings(str(Path(self.temp.name)/"stakes.db"))
        self.engine=Engine(self.settings); self.now=time.time()
        for uid in ("1234","200","300"):
            self.engine.register_user(uid,"Player")
            with self.engine._transaction() as db:
                change_balance(db,uid,Fraction(100),"test_funding",self.now)

    def state(self, uid="200", room="main", now=None):
        return self.engine.state(uid,self.now if now is None else now,room_id=room)

    def reserve(self, uid="200", room="main", card=1):
        return self.engine.act(uid,self.state(uid,room)["game"]["id"],"select",card_id=card,now=self.now)

    def save(self, choices):
        return self.engine.update_stakes("1234",self.engine.stake_settings("1234")["version"],choices,self.now)

    def test_rooms_have_independent_cartelas_charges_and_pools(self):
        self.assertEqual([c['amount'] for c in self.engine.stakes("200",self.now)['choices']],[10,20])
        first=self.reserve()
        second=self.reserve("300","choice-2")
        self.assertNotEqual(first['game']['id'],second['game']['id'])
        self.assertEqual(first['game']['reserved'],[1]); self.assertEqual(second['game']['reserved'],[1])
        self.assertEqual(first['game']['pool'],'8'); self.assertEqual(second['game']['pool'],'16')
        self.assertEqual(self.state()['user']['balance'],'90')
        self.assertEqual(self.state("300","choice-2")['user']['balance'],'80')
        self.reserve("200","choice-2",2)
        self.assertEqual(self.state()['user']['balance'],'70')
        self.assertEqual(self.state()['game']['my_cards'][0]['id'],1)
        self.assertEqual([c['id'] for c in self.state(room="choice-2")['game']['my_cards']],[2])
        restarted=Engine(self.settings)
        self.assertEqual(restarted.state("200",self.now,room_id="main")['game']['id'],first['game']['id'])

    def test_player_minimums_are_not_combined_across_rooms(self):
        current=self.engine.admin_settings("1234")
        self.engine.update_room_settings("1234",current['version'],{**current['settings'],'min_players':2},self.now)
        self.reserve(); self.reserve("300","choice-2")
        for room in ('main','choice-2'):
            game=self.state(room=room,now=self.now+10000)['game']
            self.assertEqual(game['phase'],'registration'); self.assertTrue(game['waiting_for_players'])
            self.assertEqual(game['players'],1); self.assertEqual(game['called'],[])

    def test_concurrent_reservations_in_two_rooms_cannot_overdraw_shared_wallet(self):
        rounds=[self.state(room=room)['game']['id'] for room in ('main','choice-2')]
        with self.engine._transaction() as db:
            change_balance(db,'200',Fraction(-80),'test_funding',self.now)
        def choose(round_id):
            try:
                Engine(self.settings).act('200',round_id,'select',card_id=1,now=self.now)
                return True
            except GameError as error:
                self.assertEqual(error.code,'insufficient_balance')
                return False
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sum(pool.map(choose,rounds)),1)
        with self.engine._transaction() as db:
            spent=-sum((Fraction(r[0]) for r in db.execute("SELECT amount FROM wallet_ledger WHERE user_id='200' AND reason='entry'").fetchall()),Fraction())
        self.assertEqual(Fraction(self.state()['user']['balance']),20-spent)
        self.assertGreaterEqual(20-spent,0)

    def test_cancelling_nonprimary_room_refunds_only_that_room(self):
        main=self.reserve(); other=self.reserve('300','choice-2')
        self.engine.cancel_round('1234',other['game']['id'],'Cancel this stake',self.now)
        self.assertEqual(self.state('300','choice-2')['user']['balance'],'100')
        self.assertEqual(self.state()['user']['balance'],'90')
        self.assertEqual(self.state()['game']['id'],main['game']['id'])
        self.assertEqual(self.state()['game']['pool'],'8')

    def test_price_changes_wait_for_paid_round_and_refunds_use_original_price(self):
        first=self.reserve()
        self.save([{'id':'main','amount':15},{'id':'choice-2','amount':25}])
        options=self.engine.stakes('200',self.now)['choices']
        self.assertEqual((options[0]['amount'],options[0]['next_amount']),(10,15))
        self.assertEqual(options[1]['amount'],25)
        self.assertEqual(self.reserve('300',card=2)['game']['entry_credits'],10)
        result=self.engine.cancel_round('1234',first['game']['id'],'End test round',self.now)
        self.assertEqual(result['game']['pool'],'0')
        self.assertEqual(self.state()['user']['balance'],'100')
        self.assertEqual(self.state('300')['user']['balance'],'100')
        self.assertEqual(self.state(now=self.now+21)['game']['entry_credits'],15)

    def test_only_owner_edits_valid_unique_choices_and_versions(self):
        Wallet(self.engine).update_members('1234',member='300')
        current=self.engine.stake_settings('300')
        self.assertFalse(current['can_edit'])
        with self.assertRaises(GameError): self.engine.update_stakes('300',0,[{'id':'main','amount':5}],self.now)
        for choices in ([],[{'id':'main','amount':True}],[{'id':'main','amount':0}],
                        [{'id':'main','amount':10},{'id':'choice-2','amount':10}],
                        [{'id':'untrusted-room','amount':10}]):
            with self.subTest(choices=choices), self.assertRaises(GameError): self.save(choices)
        saved=self.save([{'id':'main','amount':5},{'id':None,'amount':30},{'id':None,'amount':50}])
        self.assertEqual(len(saved['choices']),3)
        with self.assertRaises(GameError) as error:
            self.engine.update_stakes('1234',0,saved['choices'],self.now)
        self.assertEqual(error.exception.code,'stale_settings')
        with self.assertRaises(GameError): self.state(room='untrusted-room')

    def test_changed_empty_price_rejects_old_preview_and_last_release_adopts_new_price(self):
        old=self.state()['game']['id']
        self.save([{'id':'main','amount':15},{'id':'choice-2','amount':20}])
        with self.assertRaises(GameError): self.engine.act('200',old,'select',card_id=1,now=self.now)
        self.assertEqual(self.state()['user']['balance'],'100')
        paid=self.reserve()
        self.save([{'id':'main','amount':25},{'id':'choice-2','amount':20}])
        released=self.engine.act('200',paid['game']['id'],'release',card_id=1,now=self.now)
        self.assertEqual(released['user']['balance'],'100')
        self.assertEqual(released['game']['entry_credits'],25)
        self.assertNotEqual(released['game']['id'],paid['game']['id'])

    def test_removing_reserved_room_is_rejected_and_removed_empty_room_cannot_charge(self):
        first=self.reserve()
        before=self.state()['user']['balance']
        with self.assertRaises(GameError) as error: self.save([{'id':'choice-2','amount':20}])
        self.assertEqual(error.exception.code,'stake_in_use')
        other=self.state(room='choice-2')['game']['id']
        self.save([{'id':'main','amount':10}])
        with self.assertRaises(GameError): self.state(room='choice-2')
        with self.assertRaises(GameError): self.engine.act('200',other,'select',card_id=2,now=self.now)
        self.assertEqual(self.state()['user']['balance'],before)
        self.assertEqual(self.state()['game']['id'],first['game']['id'])

    def test_legacy_round_migrates_without_replacing_paid_cards(self):
        first=self.reserve()
        with self.engine._transaction() as db:
            db.execute('DROP TABLE game_rooms')
        restored=Engine(self.settings)
        self.assertEqual(restored.state('200',self.now)['game']['id'],first['game']['id'])
        self.assertEqual(restored.state('200',self.now)['user']['balance'],'90')
        restored.stakes('200',self.now)
        self.assertEqual(Engine(self.settings).state('200',self.now)['game']['id'],first['game']['id'])

    def test_each_room_settles_once_with_its_own_fee(self):
        self.reserve(); self.reserve('300','choice-2')
        self.engine.tick(self.now+60)
        with self.engine._transaction() as db:
            db.execute('UPDATE entries SET marks=?',(json.dumps([0,1,2,3,4,12]),))
        self.engine.tick(self.now+66)
        self.engine.tick(self.now+66)
        self.assertEqual(self.state(now=self.now+66)['user']['balance'],'98')
        self.assertEqual(self.state('300','choice-2',self.now+66)['user']['balance'],'96')
        with self.engine._transaction() as db:
            self.assertEqual(sorted(r[0] for r in db.execute('SELECT fee FROM house_ledger').fetchall()),['2','4'])
            self.assertEqual(db.execute("SELECT COUNT(*) FROM wallet_ledger WHERE reason='prize'").fetchone()[0],2)

    def test_api_scopes_state_and_validates_stake_edit_permissions(self):
        with TestClient(create_app(self.settings)) as client:
            self.assertEqual(client.get('/api/stakes').status_code,401)
            catalog=client.get('/api/stakes',headers=headers(200)).json()
            self.assertEqual(len(catalog['choices']),2)
            first=client.get('/api/state?room=main',headers=headers(200)).json()
            second=client.get('/api/state?room=choice-2',headers=headers(200)).json()
            self.assertEqual(second['game']['entry_credits'],20)
            self.assertNotEqual(first['game']['id'],second['game']['id'])
            owner=client.get('/api/owner/settings?room=choice-2',headers=headers(1234)).json()
            self.assertEqual(owner['current_round']['id'],second['game']['id'])
            body={'version':0,'choices':[{'id':'main','amount':10}]}
            self.assertEqual(client.put('/api/admin/stakes',headers=headers(200),json=body).status_code,403)
            self.assertEqual(client.put('/api/admin/stakes',headers=headers(1234),json=body).status_code,200)
            self.assertEqual(client.get('/api/state?room=choice-2',headers=headers(200)).status_code,409)

    def test_deposit_starts_with_receiving_details_and_short_instructions(self):
        update={'update_id':65001,'message':{'chat':{'id':200,'type':'private'},'from':{'id':200},'text':'/deposit'}}
        prompt=reply_for(update,self.settings,self.engine)['text']
        self.assertIn('Sample Receiver',prompt); self.assertIn('0922222222',prompt)
        self.assertNotIn('The payer can be someone else',prompt)
        self.assertNotIn('amount comes from',prompt)


if __name__=='__main__': unittest.main()
