import asyncio
import json
import logging
import tempfile
import unittest
from collections import defaultdict
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from python_socks import ProxyConnectionError
from telethon.network.connection.tcpfull import ConnectionTcpFull
from account_proxy import ProxyHealth, parse_proxy, probe_proxy, proxy_for_session, proxy_label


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

    def test_standalone_session_uses_saved_proxy_and_rejects_bad_config(self):
        proxy_url = "http://user:password@127.0.0.1:3128"
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "one.json"
            self.assertIsNone(proxy_for_session("Session/one.session", directory))
            config.write_text(json.dumps({"proxy": proxy_url}))
            self.assertEqual(proxy_for_session("Session/one.session", directory), parse_proxy(proxy_url))
            config.write_text(json.dumps({"proxy": "not-a-proxy"}))
            with self.assertRaises(ValueError):
                proxy_for_session("Session/one.session", directory)


class AccountProxyUpdateTests(unittest.IsolatedAsyncioTestCase):
    async def test_telethon_does_not_open_direct_socket_after_proxy_failure(self):
        proxy = parse_proxy("http://user:password@127.0.0.1:3128")
        connection = ConnectionTcpFull("149.154.167.50", 443, 2,
                                       loggers=defaultdict(lambda: logging.getLogger("test")),
                                       proxy=proxy)
        with patch.object(connection, "_proxy_connect",
                          new=AsyncMock(side_effect=ProxyConnectionError("failed"))), patch(
                              "telethon.network.connection.connection.asyncio.open_connection",
                              new=AsyncMock()) as direct:
            with self.assertRaises(ProxyConnectionError):
                await connection._connect(timeout=1)
            direct.assert_not_awaited()

    async def test_probe_uses_proxy_for_telegram_endpoint(self):
        proxy_url = "http://user:password@127.0.0.1:3128"
        socket = SimpleNamespace(close=Mock())
        gateway = SimpleNamespace(connect=AsyncMock(return_value=socket))
        with patch("account_proxy.Proxy.from_url", return_value=gateway) as factory:
            self.assertTrue(await probe_proxy(proxy_url))
        factory.assert_called_once_with(proxy_url)
        gateway.connect.assert_awaited_once()
        self.assertEqual(gateway.connect.await_args.kwargs["dest_host"], "149.154.167.50")
        socket.close.assert_called_once()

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
                                SECURITY=SimpleNamespace(lock=asyncio.Lock()),
                                PROXY_HEALTH=SimpleNamespace(verify=AsyncMock(return_value=True))), patch.object(
                                    main, "connect_account", new=AsyncMock(return_value=True)) as connect:
                response = await main.api_account_proxy(request)
            self.assertEqual(response.status, 200)
            self.assertNotIn("password", response.text)
            self.assertEqual(json.loads((root / "one.json").read_text())["proxy"], proxy_url)
            client.disconnect.assert_awaited_once()
            client.set_proxy.assert_called_once_with(parse_proxy(proxy_url))
            connect.assert_awaited_once_with(account)

    async def test_unreachable_proxy_blocks_connection_without_telegram_request(self):
        import main
        client = SimpleNamespace(connect=AsyncMock(), disconnect=AsyncMock())
        account = main.Account("one", client)
        account.proxy_url = "http://user:password@127.0.0.1:3128"
        health = SimpleNamespace(verify=AsyncMock(return_value=False))
        with patch.multiple(main, PROXY_HEALTH=health, ACCOUNT_ACTIVITY=None):
            self.assertFalse(await main.connect_account(account))
        client.connect.assert_not_awaited()
        self.assertEqual(account.error_kind, "proxy")
        self.assertIsNone(account.next_retry_at)

    async def test_failed_proxy_disconnects_active_account(self):
        import main
        disconnected = asyncio.Event()

        async def disconnect():
            disconnected.set()

        client = SimpleNamespace(disconnect=disconnect)
        account = main.Account("one", client)
        account.proxy_url = "http://user:password@127.0.0.1:3128"
        account.me = SimpleNamespace(id=1)
        health = SimpleNamespace(verify=AsyncMock(return_value=False))
        with patch.multiple(main, ACCOUNTS={"one": account}, PROXY_HEALTH=health,
                            ACCOUNT_ACTIVITY=None):
            task = asyncio.create_task(main.monitor_account_proxies())
            try:
                await asyncio.wait_for(disconnected.wait(), 1)
                self.assertIsNone(account.me)
                self.assertEqual(account.error_kind, "proxy")
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    async def test_proxy_health_check_shares_concurrent_probe(self):
        started = asyncio.Event()
        release = asyncio.Event()
        calls = []

        async def check(value):
            calls.append(value)
            started.set()
            await release.wait()
            return True

        health = ProxyHealth(check=check)
        proxy = "http://user:password@127.0.0.1:3128"
        checks = [asyncio.create_task(health.verify(proxy)) for _ in range(2)]
        await asyncio.wait_for(started.wait(), 1)
        self.assertEqual(len(health.inflight), 1)
        release.set()
        self.assertEqual(await asyncio.gather(*checks), [True, True])
        self.assertTrue(await health.verify(proxy))
        self.assertEqual(calls, [proxy])

    async def test_replace_failed_proxy_updates_every_account_in_group(self):
        import main
        old_proxy = "http://old:password@127.0.0.1:3128"
        new_proxy = "http://new:password@127.0.0.2:3128"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            accounts = {}
            for name in ("one", "two"):
                (root / f"{name}.json").write_text(json.dumps({"proxy": old_proxy}))
                client = SimpleNamespace(disconnect=AsyncMock(), set_proxy=Mock())
                account = main.Account(name, client)
                account.proxy_url = old_proxy
                account.error_kind = "proxy"
                accounts[name] = account
            request = SimpleNamespace(json=AsyncMock(return_value={
                "names": ["one", "two"], "proxy": new_proxy}))
            health = SimpleNamespace(verify=AsyncMock(return_value=True))
            with patch.multiple(main, ACCOUNTS=accounts, ACCOUNT_DIR=root, PROXY_HEALTH=health,
                                SECURITY=SimpleNamespace(lock=asyncio.Lock())), patch.object(
                                    main, "connect_account", new=AsyncMock(return_value=True)) as connect:
                response = await main.api_replace_failed_proxies(request)
            self.assertEqual(response.status, 200)
            self.assertEqual(json.loads(response.text), {"total": 2, "connected": 2})
            self.assertNotIn("password", response.text)
            self.assertEqual(connect.await_count, 2)
            for name, account in accounts.items():
                self.assertEqual(json.loads((root / f"{name}.json").read_text())["proxy"], new_proxy)
                account.client.set_proxy.assert_called_once_with(parse_proxy(new_proxy))

    async def test_failed_replacement_check_preserves_existing_proxy(self):
        import main
        old_proxy = "http://old:password@127.0.0.1:3128"
        account = main.Account("one", SimpleNamespace(disconnect=AsyncMock()))
        account.proxy_url = old_proxy
        account.error_kind = "proxy"
        request = SimpleNamespace(json=AsyncMock(return_value={
            "names": ["one"], "proxy": "http://new:password@127.0.0.2:3128"}))
        with patch.multiple(main, ACCOUNTS={"one": account},
                            PROXY_HEALTH=SimpleNamespace(verify=AsyncMock(return_value=False))):
            with self.assertRaises(Exception) as caught:
                await main.api_replace_failed_proxies(request)
        self.assertEqual(caught.exception.status, 503)
        self.assertEqual(account.proxy_url, old_proxy)
        account.client.disconnect.assert_not_awaited()
