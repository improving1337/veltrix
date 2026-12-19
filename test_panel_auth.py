import asyncio
import re
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

import main
import panel_auth as auth
import panel_users


def owner_headers(app):
    def session(request):
        if request.cookies.get(auth.SESSION) == "test":
            return {"name": "admin", "rev": None}

    app[auth.AUTH] = SimpleNamespace(session=session)
    return {"Cookie": auth.SESSION + "=test", "X-Panel": "1"}


def install_auth(app, directory, users):
    config = dict(PANEL_BOT_TOKEN="test", PANEL_ADMIN_IDS="1,3")
    service = auth.Login(directory, users, lambda key: config.get(key, ""))
    service.bot = "testbot"
    service.listen = AsyncMock()
    service.api = AsyncMock(return_value={"message_id": 17})
    service.register(app)
    return service


async def start_request(client, **body):
    response = await client.post("/api/auth/start", json=body)
    if (await response.json()).get("prepare"):
        client.session.cookie_jar.update_cookies({auth.DEVICE: response.cookies[auth.DEVICE].value})
        response = await client.post("/api/auth/start", json=body)
    return response


async def approve(client, service, name, uid):
    start = await start_request(client, username=name)
    rid = (await start.json())["id"]
    client.session.cookie_jar.update_cookies({auth.DEVICE: start.cookies[auth.DEVICE].value})
    await service.handle(uid, "allow:" + rid)
    result = await client.post("/api/auth/poll", json=dict(id=rid))
    assert (await result.json()).get("ok")
    client.session.cookie_jar.update_cookies({auth.SESSION: result.cookies[auth.SESSION].value})
    return rid


class LoginTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = folder.name
        app = web.Application(middlewares=[main.auth_mw])
        users = panel_users.PanelUsers(self.root)
        users.register(app)
        self.service = install_auth(app, self.root, users)
        app.router.add_get("/api/me", main.api_me)
        self.client = TestClient(TestServer(app), headers={"X-Panel": "1"})
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def start(self):
        res = await start_request(self.client)
        self.rid = (await res.json())["id"]
        self.device = res.cookies[auth.DEVICE].value
        self.client.session.cookie_jar.update_cookies({auth.DEVICE: self.device})
        await asyncio.sleep(0)

    async def post(self, action, **kw):
        return await self.client.post("/api/auth/" + action, json=dict(id=self.rid, **kw))

    async def test_cookie_roundtrip_precedes_owner_request(self):
        for _ in range(2):
            res = await self.client.post("/api/auth/start", json={})
            self.assertTrue((await res.json())["prepare"])
            self.assertTrue(res.cookies[auth.DEVICE]["secure"])
        self.assertEqual(self.service.one("SELECT count(*) FROM requests")[0], 0)
        self.service.api.assert_not_awaited()
        await self.start()
        self.assertEqual(self.service.record(self.rid)["name"], "admin")
        await self.service.handle("1", "allow:" + self.rid)
        self.client.session.cookie_jar.clear()
        self.assertEqual((await (await self.post("poll")).json())["state"], "missing_cookie")
        self.client.session.cookie_jar.update_cookies({auth.DEVICE: self.device})
        self.assertIn(auth.SESSION, (await self.post("poll")).cookies)

    async def test_code_bound_to_browser_single_use_and_revoke(self):
        await self.start()
        codes = {
            c.kwargs["chat_id"]: re.search(r"<code>([0-9]{5})</code>", c.kwargs["text"])[1]
            for c in self.service.api.await_args_list
            if c.args[0] == "sendMessage"
        }
        self.assertNotEqual(codes["1"], codes["3"])
        self.client.session.cookie_jar.clear()
        rejected = await self.post("verify", code=codes["1"])
        self.assertNotIn(auth.SESSION, rejected.cookies)
        self.client.session.cookie_jar.update_cookies({auth.DEVICE: self.device})
        res = await self.post("verify", code=codes["3"])
        token = res.cookies[auth.SESSION]
        self.assertTrue(token["secure"] and token["httponly"])
        self.assertEqual(token["samesite"], "Strict")
        self.assertEqual(self.service.record(self.rid)["actor"], "3")
        self.assertNotIn(auth.SESSION, (await self.post("verify", code=codes["1"])).cookies)
        self.client.session.cookie_jar.update_cookies({auth.SESSION: token.value})
        self.assertEqual((await self.client.get("/api/me")).status, 200)
        reopened = auth.Login(
            self.root, self.service.users, lambda k: "1,3" if k == "PANEL_ADMIN_IDS" else ""
        )
        self.addCleanup(reopened.db.close)
        request = SimpleNamespace(cookies={auth.DEVICE: self.device, auth.SESSION: token.value})
        self.assertEqual(reopened.session(request)["id"], self.rid)
        await self.service.handle("3", "end:" + self.rid)
        self.assertEqual((await self.client.get("/api/me")).status, 401)

    async def test_approval_scope_expiry_and_denial(self):
        await self.start()
        await self.service.handle("4", "allow:" + self.rid)
        self.assertEqual((await (await self.post("poll")).json())["state"], "pending")
        await self.service.handle("1", "deny:" + self.rid)
        await self.service.handle("1", "allow:" + self.rid)
        self.assertEqual((await (await self.post("poll")).json())["state"], "denied")
        await self.start()
        await self.service.handle("1", "allow:" + self.rid)
        self.service.sql("UPDATE requests SET created=created-301")
        self.assertEqual((await (await self.post("poll")).json())["state"], "expired")
        await self.start()
        await self.post("cancel")
        self.assertEqual(self.service.record(self.rid)["state"], "cancelled")

    async def test_device_list_revoke_others_and_logout(self):
        first = await approve(self.client, self.service, "admin", "1")
        self.client.session.cookie_jar.clear()
        second = await approve(self.client, self.service, "admin", "3")
        rows = (await (await self.client.get("/api/devices")).json())["items"]
        self.assertEqual({r["id"] for r in rows}, {first, second})
        self.assertEqual([r["id"] for r in rows if r["current"]], [second])
        await self.client.post("/api/devices", json={"id": "others"})
        self.assertEqual([r["id"] for r in self.service.active("admin")], [second])
        await self.client.post("/api/logout", json={})
        self.assertFalse(self.service.active("admin"))

    async def test_pause_limits_no_password_fallback(self):
        self.assertEqual(
            (await self.client.get("/api/me", headers={"Authorization": "Basic dGVzdDp0ZXN0"})).status, 401
        )
        await self.start()
        self.service.sql("UPDATE config SET v=2 WHERE k='errors'")
        await self.post("verify", code="bad")
        self.assertEqual(self.service.record(self.rid)["state"], "pending")
        await self.post("verify", code="bad")
        self.assertEqual(self.service.record(self.rid)["state"], "denied")
        self.assertEqual(self.service.one("SELECT count(*) FROM blocks")[0], 2)
        for r in self.service.sql("SELECT rowid FROM blocks").fetchall():
            await self.service.handle("1", "unblock:" + str(r[0]))
        await self.start()
        await self.service.handle("1", "pause")
        self.assertEqual(self.service.record(self.rid)["state"], "cancelled")
        await self.service.handle("1", "resume")
        self.service.sql("UPDATE config SET v=3 WHERE k='requests'")
        res = await start_request(self.client)
        self.assertIn("error", await res.json())

    async def test_first_contact_and_manual_block(self):
        self.service.api.return_value = None
        await self.start()
        self.assertFalse((await (await self.post("poll")).json())["delivered"])
        self.service.api.return_value = {"message_id": 25}
        await self.service.handle("1", "open:" + self.rid)
        await asyncio.sleep(0)
        self.assertTrue((await (await self.post("poll")).json())["delivered"])
        await self.service.handle("1", "block:" + self.rid)
        self.assertEqual(self.service.record(self.rid)["state"], "denied")
        self.assertEqual(self.service.one("SELECT kind FROM blocks")[0], "Браузер")
        await self.service.handle("1", "blocks")
        self.assertIn("Снять", self.service.api.await_args.kwargs["reply_markup"]["inline_keyboard"][0][0]["text"])

    async def test_concurrent_redemption_has_one_winner(self):
        await self.start()
        await self.service.handle("1", "allow:" + self.rid)
        responses = await asyncio.gather(self.post("poll"), self.post("verify", code="12345"))
        self.assertEqual(sum(auth.SESSION in response.cookies for response in responses), 1)
        self.assertEqual(self.service.one("SELECT count(*) FROM sessions")[0], 1)
        self.assertEqual(self.service.one("SELECT count(hash) FROM codes")[0], 0)

    async def test_no_bot_or_unknown_account_cannot_grant_access(self):
        result = await start_request(self.client,username="unknown")
        rid = (await result.json())["id"]
        self.assertEqual(await self.service.handle("1", "allow:" + rid), "Нет доступа")
        self.service.token = ""
        res = await start_request(self.client)
        self.assertIn("error", await res.json())
