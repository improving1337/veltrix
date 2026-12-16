import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from telethon import types
from telethon.tl.functions import channels, messages, chatlists

import automatic
import cs3bet
import main
from account_activity import AccountActivity
from panel_settings import PanelSettings


class AccountActivityTests(unittest.TestCase):
    def test_freeze_report_preserves_first_event_and_excludes_later_actions(self):
        with tempfile.TemporaryDirectory() as directory:
            activity = AccountActivity(directory)
            acc = SimpleNamespace(name='sample', me=SimpleNamespace(id=12), client=SimpleNamespace(),
                                  import_metadata={}, freeze=None)
            activity.observe(acc)
            with patch("account_activity.time.time", side_effect=[10, 20, 30, 40]):
                activity.remember(acc.client.activity_identity, channels.JoinChannelRequest(
                    types.InputChannel(123, 456)))
                activity.remember(acc.client.activity_identity, messages.SendMessageRequest("me", "text"))
                acc.freeze = {"frozen": True, "since": 15}
                activity.observe(acc)
                activity.observe(acc)
            activity.db.close()
            activity = AccountActivity(directory)
            acc.me = None
            activity.observe(acc, session_lost=True)
            activity.observe(acc, session_lost=True)
            report = activity.freeze_report()
            member, = report["sources"][0].pop("members")
            self.assertEqual(member["identity"], "id:12")
            self.assertIsNotNone(member["lost"])
            self.assertEqual(report, {
                "sources": [{"source": "None", "total": 1, "frozen": 1, "lost": 1, "first_added": None}],
                "hidden_sources": [],
                "actions": [{"label": "Подписка на канал · канал 123", "count": 1}],
            })
            activity.db.close()

    def test_freeze_source_rename_first_added_and_hide_survive_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            activity = AccountActivity(directory)
            for identity, added in ((1, 200), (2, 100)):
                account = SimpleNamespace(
                    name=f"session_{identity}", me=SimpleNamespace(id=identity),
                    client=SimpleNamespace(), import_metadata={"import_source": "Партия", "added_at": added},
                    freeze=None)
                activity.observe(account)
            group, = activity.freeze_report()["sources"]
            self.assertEqual(group["first_added"], 100)
            activity.rename_source("Партия", "Новый источник")
            activity.set_source_hidden("Новый источник", True)
            activity.db.close()
            activity = AccountActivity(directory)
            self.assertEqual(activity.freeze_report()["sources"], [])
            self.assertEqual(activity.freeze_report()["hidden_sources"], ["Новый источник"])
            activity.set_source_hidden("Новый источник", False)
            group, = activity.freeze_report()["sources"]
            self.assertEqual((group["source"], group["first_added"], group["total"]),
                             ("Новый источник", 100, 2))
            activity.db.close()

    def test_counts_and_acknowledgments_survive_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            activity = AccountActivity(directory)
            activity.count("one", requests=3, actions=1)
            activity.count("other", errors=1)
            activity.issue("one", "session")
            activity.issue("one", "session")
            first, = activity.notices()
            activity.acknowledge([first["id"]])
            activity.flush()
            activity.db.close()

            activity = AccountActivity(directory)
            self.assertEqual(activity.report("one", 7)["counts"], {"requests": 3, "actions": 1})
            activity.issue("one", "session")
            self.assertEqual(activity.notices(), [])
            activity.resolve("one", ["session"])
            activity.issue("one", "session")
            second, = activity.notices()
            self.assertNotEqual(first["id"], second["id"])
            activity.db.close()

    def test_thumb_budget_for_news_even_when_model_only_suggests_thumb(self):
        result = automatic.validated_reaction_plan(
            {"reactions": [{"emoji": "👍", "count": 50}]}, 30, ["❤️", "👍", "🔥"],
        )
        counts = {item["emoji"]: item["count"] for item in result["reactions"]}
        self.assertEqual(sum(counts.values()), 30)
        self.assertLessEqual(counts.get("👍", 0), 6)
        self.assertGreater(counts["❤️"], counts.get("👍", 0))


class PanelActivityIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_freeze_source_rename_updates_account_config(self):
        with tempfile.TemporaryDirectory() as directory:
            account_dir = Path(directory) / "Account"
            account_dir.mkdir()
            config = account_dir / "sample.json"
            config.write_text(json.dumps({"import_source": "Партия", "added_at": 100}),
                              encoding="utf-8")
            activity = AccountActivity(directory)
            account = SimpleNamespace(
                name="sample", me=SimpleNamespace(id=12), client=SimpleNamespace(),
                import_metadata={"import_source": "Партия", "added_at": 100}, freeze=None)
            activity.observe(account)
            request = SimpleNamespace(json=AsyncMock(return_value={
                "source": "Партия", "new_source": "Новый источник"}))
            with (patch.object(main, "ACCOUNT_ACTIVITY", activity),
                  patch.object(main, "ACCOUNTS", {"sample": account}),
                  patch.object(main, "ACCOUNT_DIR", account_dir)):
                response = await main.api_freeze_source_rename(request)
            self.assertEqual(response.status, 200)
            self.assertEqual(account.import_metadata["import_source"], "Новый источник")
            self.assertEqual(json.loads(config.read_text(encoding="utf-8"))["import_source"],
                             "Новый источник")
            self.assertEqual(activity.freeze_report()["sources"][0]["source"], "Новый источник")
            activity.db.close()

    async def test_cs3bet_toggle_starts_and_cancels_poller_and_requests(self):
        with tempfile.TemporaryDirectory() as directory:
            preferences = PanelSettings(directory)
            preferences.values["cs3bet_enabled"] = False
            app = web.Application()
            polling, stopped, requested, cancelled = (asyncio.Event() for _ in range(4))

            async def poller(clients):
                polling.set()
                try:
                    await asyncio.Future()
                finally:
                    stopped.set()

            async def held_request(request):
                requested.set()
                try:
                    await asyncio.Future()
                finally:
                    cancelled.set()

            with patch.object(cs3bet, "poller_loop", poller), patch.object(cs3bet, "state_load"):
                synchronize = cs3bet.register_all(app, lambda: {}, enabled=lambda: preferences.values["cs3bet_enabled"])

                async def on_change(previous, current):
                    await synchronize()

                preferences.on_change = on_change
                app.router.add_post("/settings", preferences.update)
                app.router.add_get("/api/cs3bet/held", held_request)
                async with TestClient(TestServer(app)) as client:
                    self.assertEqual((await client.get("/api/cs3bet/state")).status, 404)
                    self.assertFalse(polling.is_set())
                    self.assertEqual((await client.post("/settings", json={"cs3bet_enabled": True})).status, 200)
                    await asyncio.wait_for(polling.wait(), 1)
                    request = asyncio.create_task(client.get("/api/cs3bet/held"))
                    await asyncio.wait_for(requested.wait(), 1)
                    self.assertEqual((await client.post("/settings", json={"cs3bet_enabled": False})).status, 200)
                    self.assertTrue(stopped.is_set())
                    self.assertTrue(cancelled.is_set())
                    self.assertEqual((await request).status, 503)

    def test_inbox_media_cache_has_a_byte_limit(self):
        cache = {}
        with (patch.object(main, "CACHE", cache), patch.object(main, "MEDIA_CACHE_LIMIT", 4),
              patch.object(main, "MEDIA_CACHE_ENTRY", 3)):
            main.store_media_cache("first", (1, b"abc"))
            main.store_media_cache("second", (2, b"de"))
            main.store_media_cache("large", (3, b"1234"))
            self.assertEqual(list(cache), ["second"])

    def test_inbox_requires_russian_words_outside_links_or_usernames(self):
        for text in ("Desi jXj\nНOT BАBМ 🍑\nhttps://share.google/test",
                     "Desi jXj\nНОТ ВАВМ 🍑", "hello https://example.org/привет @привет"):
            self.assertFalse(main.contains_russian(text), text)
        for text in ("Привет! https://example.org", "Да", "СТАТУС", "Готово, login ok"):
            self.assertTrue(main.contains_russian(text), text)

    def test_inbox_reclassifies_latest_preview_and_keeps_newer_messages(self):
        card = {}
        message = SimpleNamespace(id=2, message="Привет", date=None)
        self.assertTrue(main.update_inbox_preview(card, message))
        self.assertTrue(card["russian"])
        message.message = "Hello"
        main.update_inbox_preview(card, message)
        self.assertFalse(card["russian"])
        self.assertFalse(main.update_inbox_preview(card, SimpleNamespace(id=1, message="Привет", date=None)))
        self.assertEqual(card["last_text"], "Hello")

    async def test_russian_inbox_and_local_clear(self):
        with tempfile.TemporaryDirectory() as directory:
            preferences = PanelSettings(directory)
            preferences.values["inbox_russian_only"] = True
            cards = {
                "1": {"chat_id": 1, "russian": main.contains_russian("hello"), "date": 1, "unread": 1},
                "2": {"chat_id": 2, "russian": main.contains_russian("Привет"), "date": 2, "unread": 1},
                "3": {"chat_id": 777000, "russian": False, "date": 3, "unread": 1},
            }
            with patch.object(main, "PANEL_PREFERENCES", preferences), patch.object(main, "INBOX", cards):
                view = json.loads((await main.api_inbox(None)).text)
                self.assertEqual([card["chat_id"] for card in view["items"]], [777000, 2])
                await main.api_inbox_clear(None)
                self.assertEqual(json.loads((await main.api_inbox(None)).text), {"items": [], "unread": 0})

    async def test_bulk_delete_accepts_only_confirmed_unauthorized_sessions(self):
        unauthorized = SimpleNamespace(me=None, connecting=False, error_kind="session", status=main.UNAUTHORIZED_SESSION)
        authorized = SimpleNamespace(me=object(), connecting=False, error_kind=None, status="онлайн")
        temporary = SimpleNamespace(me=None, connecting=False, error_kind="temporary", status="нет связи")
        app = web.Application()
        app.router.add_post("/accounts/delete-unauthorized", main.api_delete_unauthorized_accounts)
        accounts = {"expired": unauthorized, "connected": authorized, "temporary": temporary}
        with (patch.object(main, "ACCOUNTS", accounts),
              patch.object(main, "SECURITY", SimpleNamespace(lock=asyncio.Lock())),
              patch.object(main, "delete_account", new_callable=AsyncMock) as delete):
            async with TestClient(TestServer(app)) as client:
                response = await client.post("/accounts/delete-unauthorized", json={"names": list(accounts)})
                self.assertEqual(response.status, 400)
                delete.assert_not_awaited()
                response = await client.post("/accounts/delete-unauthorized",
                                             json={"names": list(accounts), "confirmed": True})
                self.assertEqual(await response.json(),
                                 {"removed": ["expired"], "skipped": ["connected", "temporary"], "errors": []})
                delete.assert_awaited_once_with("expired")

    async def test_leave_distinguishes_groups_channels_and_folders(self):
        class Client:
            def __init__(self):
                self.calls = []

            async def iter_dialogs(self):
                for entity in [types.Chat(1, "Group", None, 0, None, 1),
                               types.Channel(2, "Channel", None, None, broadcast=True)]:
                    yield SimpleNamespace(entity=entity, name=entity.title, input_entity=types.InputChannel(entity.id, 1))

            async def __call__(self, request):
                self.calls.append(request)
                if isinstance(request, messages.GetDialogFiltersRequest):
                    title = types.TextWithEntities("Folder", [])
                    return SimpleNamespace(filters=[types.DialogFilter(2, title, [], [], []),
                                                    types.DialogFilterChatlist(3, title, [], [])])

        client = Client()
        job = {"errors": [], "done": 0, "processed": 0}
        await main.run_account_leave(SimpleNamespace(client=client, me=True), job, {"groups", "folders"}, (0, 0))
        self.assertEqual(job["errors"], [])
        self.assertEqual(job["done"], 3)
        self.assertFalse(any(isinstance(request, channels.LeaveChannelRequest) for request in client.calls))
        shared = next(request for request in client.calls if isinstance(request, chatlists.LeaveChatlistRequest))
        self.assertEqual(shared.peers, [])
