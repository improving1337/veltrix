import asyncio
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from telethon import functions, types
from telethon.errors import FrozenMethodInvalidError

import main


def app_config(**values):
    return types.help.AppConfig(hash=1, config=types.JsonObject([
        types.JsonObjectValue(key, types.JsonNumber(value)) for key, value in values.items()
    ]))


class FreezeDetectionTests(unittest.IsolatedAsyncioTestCase):
    async def test_disconnected_healthy_account_is_ready_for_on_demand_services(self):
        client = AsyncMock()
        client.is_connected = lambda: False
        account = main.Account("disconnected", client)
        account.me = types.User(11, first_name="Test")
        account.status = "онлайн"
        with patch.object(main, "ACCOUNTS", {"disconnected": account}), patch.object(main, 'on_demand', return_value=True):
            self.assertEqual(main.ser_account(account)["status"], "Готов к работе")
            self.assertFalse(main.ser_account(account)["connected"])
            self.assertEqual(main.service_clients(), {"disconnected": client})

    async def test_frozen_session_connects_but_is_not_available_to_services(self):
        client = AsyncMock(return_value=app_config(freeze_since_date=1760000000, freeze_until_date=1762000000))
        client._operation_owner = None
        connected = True
        client.is_connected = lambda: connected
        async def disconnect():
            nonlocal connected
            connected = False
        client.disconnect = AsyncMock(side_effect=disconnect)
        client.get_me.return_value = types.User(10, first_name="Test")
        acc = main.Account("frozen", client)
        acc.handler_registered = True
        with patch.object(main, 'on_demand', return_value=True), patch.multiple(main, ACCOUNTS={"frozen": acc}, ACCOUNT_CONNECT_SEMAPHORE=asyncio.Semaphore(1),
                            ACCOUNT_FLAGS=None, INDEX={}):
            self.assertTrue(await main.connect_account(acc))
            self.assertEqual(acc.status, "Заморожен")
            item = main.ser_account(acc)
            self.assertFalse(item["connected"])
            self.assertTrue(item["frozen"])
            self.assertEqual(item["freeze"], {"frozen": True, "since": 1760000000, "until": 1762000000})
            self.assertEqual(main.service_clients(), {})
        client.assert_awaited_once()
        request = client.await_args.args[0]
        self.assertIsInstance(request, functions.help.GetAppConfigRequest)
        self.assertEqual(request.hash, 0)
        client.send_message.assert_not_awaited()

    async def test_clear_config_and_unknown_check_are_distinct(self):
        client = AsyncMock(return_value=app_config())
        self.assertEqual(await main.check_account_freeze(client), {"frozen": False})
        client.return_value = types.help.AppConfigNotModified()
        self.assertIsNone(await main.check_account_freeze(client))
        client.side_effect = TimeoutError()
        self.assertIsNone(await main.check_account_freeze(client))
        client.side_effect = FrozenMethodInvalidError(request=None)
        self.assertEqual(await main.check_account_freeze(client), {"frozen": True})

    async def test_freeze_rpc_error_on_get_me_is_displayed_without_reconnect(self):
        client = AsyncMock()
        client.get_me.side_effect = FrozenMethodInvalidError(request=None)
        acc = main.Account("frozen", client)
        with patch.object(main, "ACCOUNT_CONNECT_SEMAPHORE", asyncio.Semaphore(1)):
            self.assertFalse(await main.connect_account(acc))
        self.assertTrue(main.is_frozen(acc))
        self.assertEqual(acc.error_kind, "frozen")
        self.assertIsNone(acc.next_retry_at)

    async def test_bulk_delete_only_removes_confirmed_frozen_accounts(self):
        frozen = SimpleNamespace(freeze={"frozen": True})
        active = SimpleNamespace(freeze={"frozen": False})
        request = SimpleNamespace(json=AsyncMock(return_value={
            "confirmed": True, "names": ["frozen", "active", "missing", "frozen"]
        }))
        with patch.multiple(main, ACCOUNTS={"frozen": frozen, "active": active},
                            SECURITY=SimpleNamespace(lock=asyncio.Lock()),
                            delete_account=AsyncMock()):
            response = await main.api_delete_frozen_accounts(request)
            main.delete_account.assert_awaited_once_with("frozen")
        self.assertEqual(json.loads(response.text),
                         {"removed": ["frozen"], "skipped": ["active", "missing"], "errors": []})
