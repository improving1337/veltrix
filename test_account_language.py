import asyncio
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from account_language import SessionLanguages, parse_shares, plan_languages, session_system_language


class LanguagePlanTests(unittest.TestCase):
    def test_distribution_keeps_existing_languages_and_normalizes_aliases(self):
        rows = [{"language": code, "percent": share}
                for code, share in zip(("ru", "ua", "kz", "en"), ("50", "30", "14,5", "5.5"))]
        current = {f"account_{idx:03}": "ru" if idx < 100 else "en" for idx in range(200)}
        changes, summary = plan_languages(current, parse_shares(rows))
        self.assertEqual({target["language"]: target["count"] for target in summary["targets"]},
                         {"ru": 100, "uk": 60, "kk": 29, "en": 11})
        self.assertEqual(summary["kept"], 111)
        self.assertEqual(len(changes), 89)
        self.assertTrue(all(old == "en" and new in {"uk", "kk"} for _, old, new in changes))

    def test_rounding_ties_prefer_an_account_that_can_keep_its_language(self):
        rows = [{"language": code, "percent": 50} for code in ("ru", "en")]
        changes, summary = plan_languages({"one": "en"}, parse_shares(rows))
        self.assertEqual(changes, [])
        self.assertEqual(summary["kept"], 1)


class LanguageJobTests(unittest.IsolatedAsyncioTestCase):
    async def test_all_russian_updates_both_codes_and_preserves_sessions_already_russian(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            sessions = {}
            for name, language, system in (("ready", "ru", "ru"), ("mixed", "ru", "en-US"), ("english", "en", "en")):
                (root / f"{name}.json").write_text(json.dumps({"lang_code": language, "system_lang_code": system,
                                                              "app_id": 2040}))
                init = SimpleNamespace(lang_code=language, system_lang_code=system)
                sessions[name] = SimpleNamespace(name=name, client=SimpleNamespace(_init_request=init))
            sessions["unavailable"] = SimpleNamespace(name="unavailable", client=SimpleNamespace())
            original = (root / "ready.json").read_bytes()
            manager = SessionLanguages(root, lambda: sessions, asyncio.Lock())
            app = web.Application()
            manager.register(app)
            payload = {"all_russian": True, "delay_min": 0, "delay_max": 0}
            async with TestClient(TestServer(app)) as client:
                response = await client.post("/api/2fa/languages/preview", json=payload)
                plan = await response.json()
                self.assertEqual((plan["kept"], plan["change_count"], plan["unavailable"]), (1, 2, 1))
                self.assertEqual(plan["targets"], [{"language": "ru", "current": 1, "count": 3}])
                self.assertEqual(session_system_language(sessions["mixed"]), "en-US")
                response = await client.post("/api/2fa/languages", json={**payload, "confirmed": True})
                self.assertEqual(response.status, 200)
                await manager.task
                self.assertEqual(manager.job["done"], 2)
                self.assertEqual((root / "ready.json").read_bytes(), original)
                for name in ("mixed", "english"):
                    self.assertEqual(session_system_language(sessions[name]), "ru")
                    self.assertEqual(json.loads((root / f"{name}.json").read_text()),
                                     {"lang_code": "ru", "system_lang_code": "ru", "app_id": 2040})
                self.assertEqual(manager.plan(payload)[1]["change_count"], 0)

    async def test_preview_and_job_only_write_the_sessions_that_need_changes(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            sessions = {}
            for name, code in (("a", "ru"), ("b", "en"), ("c", "en")):
                (root / (name + ".json")).write_text(json.dumps({"lang_code": code, "keep": name}))
                init = SimpleNamespace(lang_code=code, system_lang_code="en-US")
                sessions[name] = SimpleNamespace(name=name, client=SimpleNamespace(_init_request=init))
            manager = SessionLanguages(root, lambda: sessions, asyncio.Lock())
            app = web.Application()
            manager.register(app)
            parameters = {"languages": [{"language": "ru", "percent": 100}], "delay_min": 0, "delay_max": 0}
            async with TestClient(TestServer(app)) as client:
                response = await client.post("/api/2fa/languages/preview", json=parameters)
                preview = await response.json()
                self.assertEqual((preview["kept"], preview["change_count"]), (1, 2))
                original = (root / "a.json").read_bytes()
                response = await client.post("/api/2fa/languages", json=parameters)
                self.assertEqual(response.status, 400)
                response = await client.post("/api/2fa/languages", json={**parameters, "confirmed": True})
                self.assertEqual(response.status, 200)
                await manager.task
                response = await client.get("/api/2fa/languages")
                self.assertEqual((await response.json())["job"]["done"], 2)
                self.assertEqual((root / "a.json").read_bytes(), original)
                self.assertEqual(json.loads((root / "b.json").read_text()), {"lang_code": "ru", "keep": "b"})
                self.assertEqual(sessions["c"].client._init_request.lang_code, "ru")
                self.assertEqual(session_system_language(sessions["c"]), "en-US")
