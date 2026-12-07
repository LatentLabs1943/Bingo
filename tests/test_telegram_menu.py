from dataclasses import replace
from unittest.mock import Mock, patch
import unittest

from bingo.bot import TelegramError, acknowledge_callback, reply_for
from bingo.engine import Engine
from tests import test_wallet, test_webhook


def callback(action="balance", uid=200, chat_id=None, update_id=9100):
    return {"update_id": update_id, "callback_query": {
        "id": f"test-query-{update_id}", "from": {"id": uid, "first_name": "Test"},
        "data": "b:" + action, "message": {"message_id": 42,
            "from": {"id": 999999, "is_bot": True},
            "chat": {"id": uid if chat_id is None else chat_id, "type": "private"}}}}


class NativeMenuTests(unittest.TestCase):
    setUp = test_wallet.WalletTests.setUp
    make_settings = test_wallet.WalletTests.make_settings
    fund = test_wallet.WalletTests.fund
    deposit = test_wallet.WalletTests.deposit
    def test_native_menu_layout_matches_screenshot_and_launches_signed_mini_app(self):
        settings = replace(self.settings, webapp_url="https://bingo.example")
        reply = reply_for({"message": {"chat": {"id": 200, "type": "private"},
                          "from": {"id": 200}, "text": "/start"}}, settings, self.engine)
        rows = reply["reply_markup"]["inline_keyboard"]
        self.assertEqual([len(row) for row in rows], [2]*6)
        self.assertEqual(rows[0][0]["web_app"]["url"], settings.webapp_url+'#game')
        self.assertEqual(rows[0][1]["web_app"]["url"],settings.webapp_url+'#wallet')
        self.assertEqual(rows[1][0]["callback_data"], "b:deposit")
        self.assertEqual(rows[1][1]["web_app"]["url"], "https://bingo.example?view=withdrawal#wallet")
        self.assertEqual(rows[2][0]["web_app"]["url"],settings.webapp_url+'#history')
        self.assertEqual(rows[4][1]["url"], "https://t.me/Cbhapspie")

    def test_callback_reads_clicking_players_wallet_and_holds(self):
        self.fund()
        self.wallet.create("200", "withdrawal", "10", "native-withdraw-key1")
        reply = reply_for(callback(), self.settings, self.engine)
        self.assertEqual(reply["chat_id"], 200)
        self.assertIn("90.25 credits", reply["text"])
        self.assertIn("Held for withdrawal: 10.00", reply["text"])
        self.assertIn("0.00 credits", reply_for(callback(uid=300), self.settings, self.engine)["text"])

    def test_register_button_is_idempotent_and_never_adds_funded_credits(self):
        for i in range(2):
            response = reply_for(callback("register", uid=400, update_id=9100+i), self.settings, self.engine)
            self.assertIn("full phone number", response["text"])
        self.assertEqual(self.wallet.state("400")["balance"], "0")
        with self.engine._transaction() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM ledger WHERE user_id='400' AND reason='welcome'").fetchone()[0], 1)

    def test_buttons_route_around_deposit_draft_and_cancel_after_restart(self):
        start = reply_for(callback("deposit"), self.settings, self.engine)
        self.assertIn("transaction ID", start["text"])
        self.assertEqual(start["reply_markup"]["inline_keyboard"][0][0]["callback_data"], "b:cancel")
        reply_for(callback("balance", update_id=9101), self.settings, self.engine)
        with self.engine._transaction() as db:
            self.assertEqual(db.execute("SELECT step FROM deposit_chats WHERE user_id='200'").fetchone()[0], "message")
        cancelled = reply_for(callback("cancel", update_id=9102), self.settings, Engine(self.settings))
        self.assertIn("cancelled", cancelled["text"])
        with self.engine._transaction() as db:
            self.assertIsNone(db.execute("SELECT step FROM deposit_chats WHERE user_id='200'").fetchone())

    def test_wrong_user_group_and_unknown_callback_data_are_ignored(self):
        self.assertIsNone(reply_for(callback(chat_id=300), self.settings, self.engine))
        body = callback()
        body["callback_query"]["message"]["chat"]["type"] = "group"
        self.assertIsNone(reply_for(body, self.settings, self.engine))
        self.assertIsNone(reply_for(callback("owner_secret"), self.settings, self.engine))
        for value in (None, "bad", {}, {"id": "test", "data": []}):
            self.assertIsNone(reply_for({"callback_query": value}, self.settings, self.engine))

    def test_telegram_callback_spinner_acknowledgement_is_best_effort(self):
        send = Mock(side_effect=TelegramError("query expired"))
        acknowledge_callback(callback(), self.settings, send=send)
        self.assertEqual(send.call_args.args[1], "answerCallbackQuery")
        self.assertEqual(send.call_args.args[2], {"callback_query_id": "test-query-9100"})


class NativeWebhookTests(unittest.TestCase):
    setUp = test_webhook.WebhookTests.setUp
    deliver = test_webhook.WebhookTests.deliver
    @patch("bingo.server.telegram")
    def test_webhook_delivers_callback_replies_once(self, send):
        body = callback("register", uid=1234)
        self.assertEqual(self.deliver(body).status_code, 200)
        self.assertEqual(self.deliver(body).status_code, 200)
        self.assertEqual([call.args[1] for call in send.call_args_list], ["answerCallbackQuery", "sendMessage"])
        self.assertIn("full phone number", send.call_args_list[-1].args[2]["text"])

    @patch("bingo.server.telegram")
    def test_unknown_callbacks_are_acknowledged_without_exposing_data(self, send):
        self.assertEqual(self.deliver(callback("not-supported")).status_code, 200)
        self.assertEqual(send.call_count, 1)
        self.assertEqual(send.call_args.args[1], "answerCallbackQuery")
