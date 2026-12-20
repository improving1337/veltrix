import asyncio
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import main
import panel_auth
from account_activity import AccountActivity


class AccountAlertTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = folder.name
        self.activity = AccountActivity(self.root)
        self.addCleanup(lambda: self.activity.db.close())
        self.bot = panel_auth.Login(self.root, None, lambda k: "1,3" if k == "PANEL_ADMIN_IDS" else "",
                                    activity=self.activity, status=main.bot_account_status)
        self.addCleanup(self.bot.db.close)
        self.bot.send = AsyncMock(return_value={"message_id": 1})
        self.activity.recipients = self.bot.owners
        client = SimpleNamespace(is_connected=lambda: True)
        self.acc = main.Account("A<&>", client)
        self.acc.me = SimpleNamespace(id=123)
        state = patch.multiple(main, ACCOUNT_ACTIVITY=self.activity, ACCOUNTS={self.acc.name: self.acc},
                               ACCOUNT_LOAD_ERRORS={})
        state.start()
        self.addCleanup(state.stop)

    async def test_post_link_sent_to_each_owner(self):
        self.bot.token = "test"
        self.bot.api = AsyncMock()
        self.bot.notify_publication("https://t.me/channel", 42)
        await asyncio.gather(*self.bot.tasks)
        self.assertEqual(self.bot.api.await_count, 2)
        for uid in ("1", "3"):
            self.bot.api.assert_any_await("sendMessage", chat_id=uid,
                                          text="Новый пост для автопилота: t.me/channel/42",
                                          link_preview_options={"is_disabled": True})

    async def test_delivery_survives_restart_and_web_acknowledgement(self):
        for _ in range(2):
            main.record_runtime_account_issue(self.acc.name, "FrozenMethodInvalidError")
        self.activity.acknowledge([self.activity.notices()[0]["id"]])
        self.bot.send.return_value = None
        await self.bot.send_account_alerts("1")
        self.assertEqual(self.activity.pending_alerts("1"), [])
        self.activity.db.close()
        self.bot.activity = self.activity = AccountActivity(self.root)
        self.activity.recipients = self.bot.owners
        self.activity.db.execute("UPDATE alert_delivery SET retry_at=0")
        self.bot.send.return_value = {"message_id": 42}
        self.activity.issue(self.acc.name, "frozen")
        self.assertEqual(len(self.activity.pending_alerts("1")), 1)
        await self.bot.send_account_alerts("1")
        text = self.bot.send.await_args.args[1]
        self.assertIn("Аккаунт заморожен", text)
        self.assertIn("A&lt;&amp;&gt;", text)
        self.assertEqual(self.activity.pending_alerts("1"), [])
        self.assertEqual(len(self.activity.pending_alerts("3")), 1)
        self.activity.resolve(self.acc.name, ["frozen"])
        self.activity.issue(self.acc.name, "frozen")
        self.assertEqual(len(self.activity.pending_alerts("1")), 1)

    async def test_revoke_and_ban_reasons(self):
        for error in ("SessionRevokedError", "UserDeactivatedBanError", "SessionExpiredError"):
            self.acc.me = SimpleNamespace(id=123)
            main.record_runtime_account_issue(self.acc.name, error)
            await self.bot.send_account_alerts("1")
            self.assertIn(main.DEAD_REASONS[error], self.bot.send.await_args.args[1])
            self.activity.resolve(self.acc.name, ["session"])

    async def test_initial_connection_keeps_precise_reason(self):
        self.acc.connecting = True
        self.acc.me = None
        main.record_runtime_account_issue(self.acc.name, "SessionRevokedError")
        main._failed_connect(self.acc, main.UNAUTHORIZED_SESSION, "session", session_lost=True)
        event, = self.activity.pending_alerts("1")
        self.assertEqual(event[3], main.DEAD_REASONS["SessionRevokedError"])

    async def test_transient_failures_are_quiet(self):
        main._failed_connect(self.acc, "sensitive", "temporary")
        await self.bot.send_account_alerts("1")
        self.bot.send.assert_not_awaited()
        main._failed_connect(self.acc, "sensitive", "proxy")
        await self.bot.send_account_alerts("1")
        self.assertNotIn("sensitive", self.bot.send.await_args.args[1])

    async def test_status_command_private_owners_only(self):
        frozen = main.Account("two", self.acc.client)
        frozen.freeze = {"frozen": True}
        main.ACCOUNTS["two"] = frozen
        main.ACCOUNT_LOAD_ERRORS["three"] = "private"
        self.assertEqual(await self.bot.handle("9", "status"), "Нет доступа")
        self.bot.bot = "testbot"
        updates = [dict(update_id=i, message={"from": {"id": uid}, "chat": {"type": kind, "id": uid},
                                              "text": "/status"})
                   for i, (uid, kind) in enumerate([(1, "group"), (1, "private")])]
        self.bot.api = AsyncMock(side_effect=[True, updates, asyncio.CancelledError()])
        with self.assertRaises(asyncio.CancelledError):
            await self.bot.listen()
        self.bot.send.assert_awaited_once()
        uid, text, buttons = self.bot.send.await_args.args
        self.assertEqual(uid, "1")
        self.assertIn("1 из 3", text)
        self.assertIn("Заморожены — 1", text)
        self.assertIn("Ошибки загрузки — 1", text)
        self.assertNotIn("private", text)
        self.assertEqual(buttons[0][0]["callback_data"], "status")

    async def test_status_button_edits_original_and_keeps_refresh(self):
        self.bot.api = AsyncMock(return_value=True)
        self.bot.bot = "testbot"
        callback = {"id": "cb", "from": {"id": 1}, "data": "status",
                    "message": {"chat": {"type": "private", "id": 1}, "message_id": 88}}
        self.bot.api.side_effect = [True, [{"update_id": 21, "callback_query": callback}],
                                    True, True, asyncio.CancelledError()]
        with self.assertRaises(asyncio.CancelledError):
            await self.bot.listen()
        self.bot.send.assert_not_awaited()
        edit = self.bot.api.await_args_list[2]
        self.assertEqual(edit.args, ("editMessageText",))
        self.assertEqual(edit.kwargs["message_id"], 88)
        self.assertEqual(edit.kwargs["chat_id"], "1")
        self.assertEqual(edit.kwargs["reply_markup"]["inline_keyboard"][0][0]["callback_data"], "status")
        self.assertEqual(self.bot.api.await_args_list[3].args, ("answerCallbackQuery",))

    async def test_only_owner_can_update_and_result_survives_restart(self):
        target = "a" * 40
        updater = SimpleNamespace(update_from_bot=AsyncMock(return_value={"target": target, "restarting": True}),
                                  snapshot=lambda: {"phase": "success", "current": target})
        self.bot.updater = updater
        await self.bot.update_panel("9")
        updater.update_from_bot.assert_not_awaited()
        await self.bot.update_panel("1")
        updater.update_from_bot.assert_awaited_once()
        restarted = panel_auth.Login(self.root, None, lambda k: "1" if k == "PANEL_ADMIN_IDS" else "",
                                      updater=updater)
        self.addCleanup(restarted.db.close)
        restarted.api = AsyncMock(return_value=True)
        await restarted.report_update()
        await restarted.report_update()
        restarted.api.assert_awaited_once()
        self.assertEqual(restarted.api.await_args.kwargs["message_id"], 1)
        self.assertIn("Панель обновлена", restarted.api.await_args.kwargs["text"])
