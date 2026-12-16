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

    async def test_each_request_connects_goes_online_then_offline_and_disconnects(self):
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
            self.assertEqual(rpc.await_count, 3)
            self.assertFalse(connected)
            self.assertFalse(rpc.await_args_list[0].args[1].offline)
            self.assertTrue(rpc.await_args_list[2].args[1].offline)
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

    async def test_terminal_service_errors_block_queued_requests_and_reduce_active_count(self):
        from telethon import types
        from telethon.errors import SessionRevokedError, FrozenMethodInvalidError
        from telethon.tl.functions.account import UpdateStatusRequest
        import dashboard
        for error_type in (SessionRevokedError, FrozenMethodInvalidError):
            with self.subTest(error=error_type.__name__):
                client = TrackedTelegramClient(StringSession(), 2040, 'b18441a1ff607e10a989891a5462e627')
                connected = False
                events = []

                async def connect():
                    nonlocal connected
                    connected = True
                    events.append('connect')
                    return True

                async def disconnect():
                    nonlocal connected
                    events.append('disconnect')
                    connected = False

                async def rpc(sender, request, *args):
                    if isinstance(request, UpdateStatusRequest):
                        events.append('offline' if request.offline else 'online')
                        return True
                    events.append('action')
                    raise error_type(request=None)

                client.demand_enabled = lambda: True
                client.demand_connect = connect
                client.is_connected = lambda: connected
                client.disconnect = disconnect
                client.issue_handler = main.record_runtime_account_issue
                client.account_name = 'sample'
                account = main.Account('sample', client)
                account.me = types.User(123, first_name='Test')
                with tempfile.TemporaryDirectory() as directory, patch.dict(main.ACCOUNTS, {'sample': account}, clear=True), \
                     patch.object(main, 'ACCOUNT_ACTIVITY', None), \
                     patch.object(TelegramClient, '_call', side_effect=rpc):
                    overview = dashboard.Dashboard(directory, lambda: main.ACCOUNTS, lambda: {})
                    self.assertEqual(overview.snapshot({})['active'], 1)
                    self.assertTrue(main.account_available(account))
                    with self.assertRaises(error_type):
                        await client._call(None, object())
                    self.assertEqual(events, ['connect', 'online', 'action', 'offline', 'disconnect'])
                    self.assertEqual(overview.snapshot({})['active'], 0)
                    self.assertFalse(main.account_selectable(account))
                    self.assertFalse(client.available())
                    self.assertEqual(main.order_clients(), {})
                    self.assertTrue(main.is_frozen(account) or account.error_kind == 'session')
                    with self.assertRaises(ConnectionError):
                        await client._call(None, object())
                    self.assertEqual(events.count('connect'), 1)

    async def test_periodic_presence_cannot_start(self):
        import presence
        keeper = presence.PresenceKeeper()
        keeper.start()
        self.assertIsNone(keeper.task)
        self.assertIsNone(keeper.info('sample')['next'])

    async def test_real_connection_validation_does_not_wait_on_its_own_operation_lock(self):
        from pathlib import Path
        from telethon import types, functions
        from types import SimpleNamespace
        client = TrackedTelegramClient(StringSession(), 2040, 'b18441a1ff607e10a989891a5462e627')
        connected = False
        validation = object()
        action = functions.channels.GetFullChannelRequest(types.InputChannel(42, 43))
        result = SimpleNamespace(full_chat=SimpleNamespace(
            available_reactions=types.ChatReactionsSome([types.ReactionEmoji('👍')])))
        user = types.User(123, first_name='Test')
        account = main.Account('sample', client)
        account.handler_registered = True

        async def connect():
            nonlocal connected
            connected = True

        async def disconnect():
            nonlocal connected
            connected = False

        async def get_me():
            return await client._call(client._sender, validation)

        async def rpc(sender, request, *args):
            if request is validation:
                return user
            if isinstance(request, functions.help.GetAppConfigRequest):
                return SimpleNamespace(config=types.JsonObject([]))
            return result if isinstance(request, functions.channels.GetFullChannelRequest) else True

        client.demand_enabled = lambda: True
        client.demand_connect = lambda: main.connect_account(account)
        client.is_connected = lambda: connected
        client.connect = connect
        client.disconnect = disconnect
        client.get_me = get_me
        client.get_input_entity = AsyncMock(return_value=action.channel)
        with tempfile.TemporaryDirectory() as directory, \
             patch.multiple(main, ACCOUNT_DIR=Path(directory), ACCOUNT_ACTIVITY=None,
                            ACCOUNT_FLAGS=None, INDEX={}, ACCOUNT_CONNECT_SEMAPHORE=asyncio.Semaphore(1)), \
             patch.object(TelegramClient, '_call', side_effect=rpc) as calls:
            monitor = Monitor(Path(directory) / 'automatic.json', lambda: {'sample': client})
            monitor.state['channel'] = 'https://t.me/example'
            self.assertEqual(await asyncio.wait_for(monitor.channel_reactions(), 1), {'👍'})
            self.assertIs(account.me, user)
            self.assertIsNone(account.error_kind)
            self.assertFalse(connected)
            self.assertEqual(calls.await_count, 5)  # identity, freeze check, online, action, offline
