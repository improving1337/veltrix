import asyncio
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from telethon import types
from telethon.tl.functions.account import UpdateStatusRequest

import main
from presence import PresenceKeeper
from account_probe import AccountProbe, DAY_SECONDS


class ProbeTests(unittest.IsolatedAsyncioTestCase):
    async def test_round_robin_spreads_all_accounts_over_day_and_survives_restart(self):
        now = [1000.0]
        accounts = {f'{index:03d}': object() for index in range(100)}
        checked = []

        async def verify(account):
            checked.append(account)
            return {'ok': True, 'kind': 'ok', 'message': 'Работает'}

        with tempfile.TemporaryDirectory() as directory:
            probe = AccountProbe(directory, lambda: accounts, verify, clock=lambda: now[0])
            self.assertEqual(await probe.step(), DAY_SECONDS / 100)
            self.assertEqual(len(checked), 1)
            self.assertEqual(await probe.step(), 60)
            now[0] += DAY_SECONDS / 100
            probe = AccountProbe(directory, lambda: accounts, verify, clock=lambda: now[0])
            self.assertEqual(await probe.step(), DAY_SECONDS / 100)
            self.assertIs(checked[0], accounts['000'])
            self.assertIs(checked[1], accounts['001'])
            self.assertTrue(probe.info('001')['ok'])

    async def test_five_hundred_accounts_are_checked_one_at_a_time(self):
        now = [1000.0]
        accounts = {f'{index:03d}': object() for index in range(500)}
        verify = AsyncMock(return_value={'ok': True, 'kind': 'ok', 'message': 'Работает'})
        with tempfile.TemporaryDirectory() as directory:
            probe = AccountProbe(directory, lambda: accounts, verify, clock=lambda: now[0])
            self.assertAlmostEqual(await probe.step(), DAY_SECONDS / 500)
            self.assertEqual(verify.await_count, 1)
            self.assertGreater(await probe.step(), 0)
            self.assertEqual(verify.await_count, 1)

    async def test_schedule_adapts_when_account_count_changes(self):
        now = [1000.0]
        accounts = {'000': object()}
        verify = AsyncMock(return_value={'ok': True, 'kind': 'ok', 'message': 'Работает'})
        with tempfile.TemporaryDirectory() as directory:
            probe = AccountProbe(directory, lambda: accounts, verify, clock=lambda: now[0])
            self.assertEqual(await probe.step(), DAY_SECONDS)
            accounts.update({f'{index:03d}': object() for index in range(1, 500)})
            self.assertEqual(await probe.step(), 60)
            self.assertAlmostEqual(probe.state['next_due'] - now[0], DAY_SECONDS / 500)
            now[0] += DAY_SECONDS / 500
            await probe.step()
            self.assertEqual(verify.await_count, 2)

    async def test_probe_forces_session_and_freeze_check_for_connected_account(self):
        client = SimpleNamespace(is_connected=lambda: True)
        account = main.Account('one', client)

        frozen = [False]

        async def connect(target, *, force_check=False):
            self.assertTrue(force_check)
            target.me = SimpleNamespace(id=1)
            target.freeze = {'frozen': frozen[0]}
            target.freeze_checked_at = time.time() + 1
            return True

        with patch.object(main, 'ACCOUNTS', {'one': account}), \
             patch.object(main, 'connect_account', connect), \
             patch.object(main, 'PROBE_ONLINE_SECONDS', 0), \
             patch.object(main, 'on_demand', return_value=False), \
             patch.object(main.presence.keeper, 'hold', new=AsyncMock(return_value=None)), \
             patch.object(main.presence.keeper, 'release', new=AsyncMock(return_value=None)):
            self.assertEqual((await main.probe_account(account))['kind'], 'ok')
            frozen[0] = True
            self.assertEqual((await main.probe_account(account))['kind'], 'frozen')

    async def test_probe_sends_online_then_offline_and_holds_connection(self):
        requests = []

        class Client:
            demand_idle_seconds = 5
            is_connected = lambda self: True
            _schedule_idle_disconnect = Mock()

            async def __call__(self, request):
                requests.append(request)

        client = Client()
        account = main.Account('one', client)

        async def connect(target, *, force_check=False):
            self.assertTrue(force_check)
            self.assertEqual(client.demand_idle_seconds, 13)
            target.me = SimpleNamespace(id=1)
            target.freeze = {'frozen': False}
            target.freeze_checked_at = time.time() + 1
            return True

        keeper = PresenceKeeper()
        with patch.object(main, 'ACCOUNTS', {'one': account}), \
             patch.object(main, 'connect_account', connect), \
             patch.object(main, 'on_demand', return_value=True), \
             patch.object(main.presence, 'keeper', keeper), \
             patch.object(main.asyncio, 'sleep', new_callable=AsyncMock) as sleep:
            result = await main.probe_account(account)
        self.assertTrue(result['ok'])
        self.assertEqual([request.offline for request in requests], [False, True])
        self.assertTrue(all(isinstance(request, UpdateStatusRequest) for request in requests))
        sleep.assert_awaited_once_with(8)
        self.assertEqual(client.demand_idle_seconds, 5)
        client._schedule_idle_disconnect.assert_called_once_with(delay=0)

    async def test_force_check_refreshes_connected_session_and_freeze(self):
        client = AsyncMock()
        client.is_connected = lambda: True
        client.get_me.return_value = types.User(1, first_name='Test')
        account = main.Account('one', client)
        account.me = types.User(1, first_name='Cached')
        account.handler_registered = True
        freeze = AsyncMock(return_value={'frozen': True})
        client._schedule_idle_disconnect = Mock()
        security = SimpleNamespace(state={'enabled': True}, check=AsyncMock())
        with patch.multiple(main, ACCOUNT_CONNECT_SEMAPHORE=asyncio.Semaphore(1),
                            ACCOUNT_FLAGS=None, ACCOUNT_ACTIVITY=None, INDEX={}, SECURITY=security), \
             patch.object(main, 'check_account_freeze', freeze), \
             patch.object(main, 'on_demand', return_value=True), \
             patch.object(main, 'inbox_enabled', return_value=True), \
             patch.object(main, 'load_recent_dialogs', new_callable=AsyncMock) as dialogs:
            self.assertTrue(await main.connect_account(account, force_check=True))
        client.get_me.assert_awaited_once()
        freeze.assert_awaited_once_with(client)
        security.check.assert_not_awaited()
        dialogs.assert_not_awaited()
        self.assertTrue(main.is_frozen(account))

    async def test_failed_session_is_recorded_without_blocking_next_account(self):
        now = [1000.0]
        accounts = {'one': object(), 'two': object()}
        async def verify(account):
            if account is accounts['one']:
                raise RuntimeError('private detail')
            return {'ok': True, 'kind': 'ok', 'message': 'Работает'}
        with tempfile.TemporaryDirectory() as directory:
            probe = AccountProbe(directory, lambda: accounts, verify, clock=lambda: now[0])
            await probe.step()
            self.assertEqual(probe.info('one')['message'], 'Ошибка проверки: RuntimeError')
            now[0] += DAY_SECONDS / 2
            await probe.step()
            self.assertTrue(probe.info('two')['ok'])
