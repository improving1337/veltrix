import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from aiohttp import CookieJar, web
from aiohttp.test_utils import TestClient, TestServer

import main
import panel_settings
import panel_users
from automatic_multi import Hub


class OperatorsTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.users = panel_users.PanelUsers(directory.name)
        self.preferences = panel_settings.PanelSettings(directory.name)
        app = web.Application(middlewares=[main.auth_mw, main.error_mw])
        app[main.LOGIN_SESSIONS] = {}
        app[main.LOGIN_ATTEMPTS] = {}
        self.users.register(app)
        app.router.add_post("/api/login", main.login_submit)
        app.router.add_post("/api/logout", main.login_logout)
        app.router.add_get("/api/me", main.api_me)
        app.router.add_get("/api/panel-settings", self.preferences.read)
        app.router.add_post("/api/panel-settings", self.preferences.update)
        app.router.add_get("/api/inbox", main.api_inbox)

        async def reached(request):
            return web.json_response({"ok": True})

        for method, path in (
            ("GET", "/api/overview"), ("POST", "/api/views/plan"), ("POST", "/api/reposts/plan"),
            ("GET", "/api/cs3bet/state"), ("POST", "/api/cs3bet/promo/{acc}"),
            ("GET", "/api/accounts/{acc}/chats/{chat_id}/messages"),
            ("POST", "/api/accounts/{acc}/chats/{chat_id}/send"), ("POST", "/api/update/install"),
            ("POST", "/api/automatic/channels/{id}/start"), ("POST", "/api/automatic/start-all"),
        ):
            app.router.add_route(method, path, reached)
        hub = Hub(directory.name, lambda: {})
        hub.monitors = {ident: SimpleNamespace(snapshot=lambda: {"active": True, "active_posts_count": 1,
                         "connected_accounts": 5, "reaction_prompt": "private"}, state={"channel": link})
                        for ident, link in (("a" * 16, "https://t.me/allowed"), ("b" * 16, "https://t.me/hidden"))}
        hub.order = list(hub.monitors)
        app["automatic_hub"] = hub
        app.router.add_get("/api/automatic", hub.get)
        patcher = patch.object(main, "PANEL_PASSWORD", "owner-password")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.admin = TestClient(TestServer(app), cookie_jar=CookieJar(unsafe=True), headers={"X-Panel": "1"})
        await self.admin.start_server()
        self.addAsyncCleanup(self.admin.close)
        self.assertEqual((await self.admin.post("/api/login", json={"username": "admin", "password": "owner-password"})).status, 200)
        self.member = TestClient(self.admin.server, cookie_jar=CookieJar(unsafe=True), headers={"X-Panel": "1"})
        self.addAsyncCleanup(self.member.close)

    async def login(self):
        response = await self.member.post("/api/login", json={"username": "Reader", "password": "member-123"})
        self.assertEqual(response.status, 200)

    async def create(self, **overrides):
        payload = {"username": "Reader", "password": "member-123",
                   "tabs": ["overview", "orders", "automatic", "messages", "cs3bet", "upload"],
                   "permissions": ["overview.view", "orders.views.create", "automatic.view", "automatic.control",
                                   "messages.view", "cs3bet.view", "upload.settings"],
                   "channels": ["a" * 16], **overrides}
        response = await self.admin.post("/api/users", json=payload)
        self.assertEqual(response.status, 201, await response.text())
        return payload

    async def test_acl_checks_actual_routes_and_filters_channel_responses(self):
        await self.create()
        await self.login()
        who = await (await self.member.get("/api/me")).json()
        self.assertFalse(who["owner"])
        for method, path, expected in (
            ("GET", "/api/overview", 200), ("GET", "/api/cs3bet/state", 200),
            ("POST", "/api/views/plan", 200), ("POST", "/api/reposts/plan", 403),
            ("POST", "/api/cs3bet/promo/test", 403), ("GET", "/api/users", 403),
            ("POST", "/api/update/install", 403),
            ("GET", "/api/accounts/test/chats/777000/messages", 403),
            ("GET", "/api/accounts/test/chats/0777000/messages", 403),
            ("GET", "/api/accounts/test/chats/42/messages", 200),
            ("POST", "/api/accounts/test/chats/42/send", 403),
            ("POST", "/api/automatic/channels/" + "a" * 16 + "/start", 200),
            ("POST", "/api/automatic/channels/" + "b" * 16 + "/start", 403),
            ("POST", "/api/automatic/start-all", 403),
        ):
            with self.subTest(path=path):
                response = await self.member.request(method, path)
                self.assertEqual(response.status, expected)
        snapshot = await (await self.member.get("/api/automatic")).json()
        self.assertEqual([row["id"] for row in snapshot["channels"]], ["a" * 16])
        self.assertNotIn("reaction_prompt", snapshot["channels"][0])
        denied = await self.member.post("/api/panel-settings", json={"cs3bet_enabled": False})
        self.assertEqual(denied.status, 403)
        self.assertTrue(self.preferences.values["cs3bet_enabled"])

    async def test_revocation_and_recreated_username_do_not_keep_old_privileges(self):
        payload = await self.create()
        await self.login()
        patched = await self.admin.patch("/api/users/reader", json={**payload, "password": "", "permissions": []})
        self.assertEqual(patched.status, 200)
        self.assertEqual((await self.member.get("/api/overview")).status, 403)
        rows = await (await self.admin.get("/api/users")).json()
        self.assertNotIn("digest", rows["items"][0])
        self.assertNotIn("member-123", self.users.path.read_text())
        self.assertEqual((await self.admin.delete("/api/users/reader")).status, 200)
        await self.create()
        self.assertEqual((await self.member.get("/api/me")).status, 401)
