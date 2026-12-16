import asyncio
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from telethon import TelegramClient
from telethon.sessions import StringSession

from account_activity import TrackedTelegramClient
from automatic import Monitor
from panel_settings import PanelSettings
import main
import posts


class OnDemandTests(unittest.IsolatedAsyncioTestCase):
    async def test_default_is_enabled(self):
        with tempfile.TemporaryDirectory() as directory:
            self.assertTrue(PanelSettings(directory).get()['connect_on_demand'])

    async def test_legacy_session_is_selectable_for_orders(self):
        class Client:
            def available(self):
                return True

        client = Client()
        account = main.Account('legacy', client)
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(main, 'PANEL_PREFERENCES', PanelSettings(directory)), \
             patch.dict(main.ACCOUNTS, {'legacy': account}, clear=True):
            self.assertEqual(main.order_clients(), {'legacy': client})
            self.assertEqual(main.service_clients(), {})
            joiner = posts.ViewsJoiner(main.order_clients)
            joiner._title = AsyncMock(return_value='Пост')
            plan = await joiner.make_plan('https://t.me/example/123', 1, 0, 0)
            self.assertEqual([item['account'] for item in plan['items']], ['legacy'])
            account.error_kind = 'session'
            self.assertEqual(main.order_clients(), {})
            account.error_kind = 'temporary'
            account.next_retry_at = 0
            self.assertEqual(main.order_clients(), {'legacy': client})

    async def test_autopilot_reader_uses_ready_account_without_live_connection(self):
        class Client:
            def available(self):
                return True

            def is_connected(self):
                return False

        client = Client()
        with tempfile.TemporaryDirectory() as directory:
            monitor = Monitor(f'{directory}/automatic.json', lambda: {'ready': client})
            self.assertIs(monitor.client(random_reader=True), client)

    async def test_request_wakes_and_idle_disconnects(self):
        client = TrackedTelegramClient(StringSession(), 2040, 'b18441a1ff607e10a989891a5462e627')
        connected = False
        calls = 0

        async def connect():
            nonlocal connected, calls
            connected = True
            calls += 1
            return True

        async def disconnect():
            nonlocal connected
            connected = False

        client.demand_enabled = lambda: True
        client.demand_connect = connect
        client.demand_idle_seconds = .01
        client.is_connected = lambda: connected
        client.disconnect = disconnect
        with patch.object(TelegramClient, '_call', new_callable=AsyncMock) as rpc:
            await client._call(None, object())
            self.assertEqual(calls, 1)
            self.assertEqual(rpc.await_count, 1)
            await asyncio.sleep(.03)
            self.assertFalse(connected)
            await client._call(None, object())
            self.assertEqual(calls, 2)
            await asyncio.sleep(.03)
            self.assertFalse(connected)
            await client._call(None, object())
            client._schedule_idle_disconnect(delay=0)
            await asyncio.sleep(.01)
            self.assertFalse(connected)
