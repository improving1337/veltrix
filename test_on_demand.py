import asyncio
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from telethon import TelegramClient
from telethon.sessions import StringSession

from account_activity import TrackedTelegramClient
from panel_settings import PanelSettings


class OnDemandTests(unittest.IsolatedAsyncioTestCase):
    async def test_default_is_enabled(self):
        with tempfile.TemporaryDirectory() as directory:
            self.assertTrue(PanelSettings(directory).get()['connect_on_demand'])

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
