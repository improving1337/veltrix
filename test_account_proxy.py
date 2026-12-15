import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from account_proxy import parse_proxy, proxy_label


class AccountProxyTests(unittest.TestCase):
    def test_http_proxy_with_credentials_matches_telethon_format(self):
        value = "http://proxyuser:password@192.0.2.1:3128"
        self.assertEqual(parse_proxy(value),
                         ("http", "192.0.2.1", 3128, True, "proxyuser", "password"))
        self.assertEqual(proxy_label(value), "http://192.0.2.1:3128")

    def test_rejects_missing_or_malformed_proxy(self):
        for value in (None, "", "192.0.2.1:3128", "http://host", "http://user@host:3128",
                      "http://host:99999", "http://host:3128/?secret=1", "http://host:3128\n"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                parse_proxy(value)


class AccountProxyUpdateTests(unittest.IsolatedAsyncioTestCase):
    async def test_link_import_saves_proxy_for_new_session(self):
        import main
        proxy_url = "http://user:password@127.0.0.1:3128"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name in ("Sorting", "Account", "Session", "temp"):
                (root / name).mkdir()
            (root / "Sorting" / "one.session").write_bytes(b"session")
            with patch.multiple(main, ACCOUNTS={}, ACCOUNT_DIR=root / "Account",
                                SESSION_DIR=root / "Session", SORTING_DIR=root / "Sorting",
                                TEMP_DIR=root / "temp"):
                result = main.sort_incoming(import_source="archive", proxy=proxy_url)
            self.assertEqual(result["session"], 1)
            config = json.loads((root / "Account" / "one.json").read_text())
            self.assertEqual(config["proxy"], proxy_url)

    async def test_loaded_account_client_uses_saved_proxy(self):
        import main
        proxy_url = "http://user:password@127.0.0.1:3128"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name in ("Account", "Session"):
                (root / name).mkdir()
            (root / "Account" / "one.json").write_text(json.dumps({
                "app_id": 2040, "app_hash": "hash", "proxy": proxy_url}))
            (root / "Session" / "one.session").touch()
            with patch.multiple(main, ACCOUNTS={}, ACCOUNT_DIR=root / "Account",
                                SESSION_DIR=root / "Session", PANEL_PREFERENCES=None,
                                ACCOUNT_FLAGS=None, ACCOUNT_LOAD_ERRORS={}), patch.object(
                                    main.account_activity, "TrackedTelegramClient",
                                    return_value=SimpleNamespace()) as factory:
                accounts = main.load_accounts()
            self.assertEqual(len(accounts), 1)
            self.assertEqual(factory.call_args.kwargs["proxy"], parse_proxy(proxy_url))
            self.assertEqual(accounts[0].proxy_url, proxy_url)

    async def test_profile_update_reconnects_with_new_proxy_without_returning_password(self):
        import main
        proxy_url = "http://user:password@127.0.0.1:3128"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "one.json").write_text(json.dumps({"app_id": 2040, "app_hash": "hash"}))
            client = SimpleNamespace(disconnect=AsyncMock(), set_proxy=Mock())
            account = SimpleNamespace(name="one", client=client, connecting=False,
                                      me=SimpleNamespace(id=1), proxy_url=None)
            request = SimpleNamespace(match_info={"acc": "one"}, json=AsyncMock(return_value={"proxy": proxy_url}))
            with patch.multiple(main, ACCOUNTS={"one": account}, ACCOUNT_DIR=root,
                                SECURITY=SimpleNamespace(lock=asyncio.Lock())), patch.object(
                                    main, "connect_account", new=AsyncMock(return_value=True)) as connect:
                response = await main.api_account_proxy(request)
            self.assertEqual(response.status, 200)
            self.assertNotIn("password", response.text)
            self.assertEqual(json.loads((root / "one.json").read_text())["proxy"], proxy_url)
            client.disconnect.assert_awaited_once()
            client.set_proxy.assert_called_once_with(parse_proxy(proxy_url))
            connect.assert_awaited_once_with(account)
