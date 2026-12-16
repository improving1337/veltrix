import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from telethon.errors import FloodWaitError, UserAlreadyParticipantError
from telethon.tl import functions, types

import channels
import dashboard


def channel(identity, title, **fields):
    return types.Channel(id=identity, title=title, photo=types.ChatPhotoEmpty(),
                         date=datetime.now(timezone.utc), **fields)


class JoinViewsTests(unittest.IsolatedAsyncioTestCase):
    async def test_subscription_replaces_already_joined_account_until_target_is_met(self):
        clients = {name: SimpleNamespace(is_connected=lambda: True) for name in ('a', 'b', 'c')}
        joiner = channels.ChannelJoiner(lambda: clients)
        joiner.service = 'channels'
        joiner._title = AsyncMock(return_value='Канал')
        joiner._subscribed = AsyncMock(side_effect=AssertionError('Проверка при планировании'))

        async def perform(job, item, client, kind, key):
            return ('already', 'уже в канале') if item['account'] == 'a' else ('ok', 'вошёл')

        joiner._perform = perform
        with patch('channels.random.sample', side_effect=lambda names, count: list(names)):
            plan = await joiner.make_plan('https://t.me/example', 2, 0, 0)
        self.assertEqual(plan['reserve_count'], 1)
        await joiner.start(plan['id'])
        job = next(iter(joiner.jobs.values()))
        await job['task']
        self.assertEqual(job['status'], 'done')
        self.assertEqual(job['target'], 2)
        self.assertEqual([(item['account'], item['state']) for item in job['items']],
                         [('a', 'already'), ('b', 'ok'), ('c', 'ok')])
        joiner._subscribed.assert_not_awaited()

    async def test_already_joined_is_not_counted_as_new_subscriber(self):
        client = AsyncMock(side_effect=UserAlreadyParticipantError(None))
        client.get_entity.return_value = channel(10, 'Канал', broadcast=True, access_hash=100)
        self.assertEqual(await channels.ChannelJoiner._join(
            client, 'public', 'example', {'replace_already': True}), ('already', 'уже в канале'))
        joiner = channels.ChannelJoiner(lambda: {})
        joiner._subscribed = AsyncMock(return_value=({'a'}, 0))
        joiner._join = AsyncMock()
        self.assertEqual(await joiner._perform({'replace_already': True, 'extra': None},
                                               {'account': 'a'}, client, 'public', 'example'),
                         ('already', 'уже в канале'))
        joiner._join.assert_not_awaited()

    async def test_subscription_reports_shortfall_when_no_reserve_remains(self):
        clients = {name: SimpleNamespace(is_connected=lambda: True) for name in ('a', 'b')}
        joiner = channels.ChannelJoiner(lambda: clients)
        joiner.service = 'channels'
        joiner._title = AsyncMock(return_value='Канал')

        async def perform(job, item, client, kind, key):
            return ('already', 'уже в канале') if item['account'] == 'a' else ('ok', 'вошёл')

        joiner._perform = perform
        plan = await joiner.make_plan('https://t.me/example', 2, 0, 0)
        await joiner.start(plan['id'])
        job = next(iter(joiner.jobs.values()))
        await job['task']
        self.assertEqual(job['status'], 'partial')
        self.assertEqual(sum(item['state'] == 'ok' for item in job['items']), 1)

    async def test_freshness_filter_checks_accounts_only_when_they_run(self):
        clients = {name: AsyncMock() for name in ('recent', 'old')}
        for selected in clients.values():
            selected.is_connected = lambda: True
        now = datetime.now(timezone.utc)
        clients['recent'].get_profile_photos.return_value = [SimpleNamespace(date=now - timedelta(days=2))]
        clients['old'].get_profile_photos.return_value = [SimpleNamespace(date=now - timedelta(days=9))]
        joiner = channels.ChannelJoiner(lambda: clients)
        joiner.service = 'channels'
        joiner._title = AsyncMock(return_value='Канал')
        joiner._join = AsyncMock(return_value=('ok', 'вошёл'))
        joiner._subscribed = AsyncMock(return_value=(set(), 0))
        with patch('channels.random.sample', side_effect=lambda names, count: list(reversed(names))):
            plan = await joiner.make_plan('https://t.me/example', 1, 0, 0, {'freshness_days': 7})
        for selected in clients.values():
            selected.get_profile_photos.assert_not_awaited()
        await joiner.start(plan['id'])
        job = next(iter(joiner.jobs.values()))
        await job['task']
        self.assertEqual([(item['account'], item['state']) for item in job['items']],
                         [('recent', 'skip'), ('old', 'ok')])

    async def test_maximum_and_plan_defer_membership_with_explicit_autopilot_filter(self):
        clients = {name: SimpleNamespace(is_connected=lambda: True)
                   for name in ('general', 'pilot_free', 'pilot_subscribed')}
        app = web.Application()
        app[dashboard.ORDER_SERVICES] = {}
        app[channels.ORDER_ACCOUNT_ALLOWED] = lambda name: name == 'general'
        app[channels.ORDER_ACCOUNT_METADATA] = lambda name: {
            'flag': 'general' if name == 'general' else 'autopilot'}
        channels.register(app, lambda: clients)
        joiner = app[dashboard.ORDER_SERVICES]['channels']
        joiner._title = AsyncMock(return_value='Channel')
        joiner._subscribed = AsyncMock(return_value=({'pilot_subscribed'}, 0))
        default = await joiner.eligible({})
        self.assertEqual(list(default), ['general'])
        extra = {'account_filters': [{'field': 'flag', 'op': '=', 'value': 'autopilot'}]}

        async with TestClient(TestServer(app)) as http:
            data = {'link': 'https://t.me/example', 'extra': extra}
            response = await http.post('/api/channels/available', json=data)
            self.assertEqual(await response.json(), {'count': 2, 'pool': 3, 'eligible': 2})
            data.update(count=1, delay_from=5, delay_to=5)
            response = await http.post('/api/channels/plan', json=data)
            self.assertEqual(response.status, 200)
            plan = await response.json()
            self.assertEqual(len(plan['items']), 1)
            self.assertIn(plan['items'][0]['account'], ('pilot_free', 'pilot_subscribed'))
            self.assertEqual(plan['reserve_count'], 1)
            joiner._subscribed.assert_not_awaited()

            data['link'] = 'https://t.me/another'
            response = await http.post('/api/channels/plan', json=data)
            self.assertEqual(response.status, 200)
            joiner._subscribed.assert_not_awaited()

    async def test_join_records_latest_post_and_optionally_previous(self):
        peer = channel(10, 'Новости', broadcast=True, access_hash=100)
        replies = [
            types.Message(30, types.PeerChannel(10)),
            types.MessageService(29, types.PeerChannel(10), datetime.now(timezone.utc), types.MessageActionEmpty()),
            types.Message(28, types.PeerChannel(10)),
        ]
        for value, expected in ((.25, [30, 28]), (.75, [30])):
            client = AsyncMock(return_value=SimpleNamespace(chats=[peer]))
            client.get_entity.return_value = peer
            client.get_messages.return_value = replies
            with patch('channels.random.random', return_value=value):
                status, note = await channels.ChannelJoiner._join(client, 'public', '@example')
            self.assertEqual(status, 'ok')
            self.assertIn(f'постов: {len(expected)}', note)
            request = client.await_args_list[-1].args[0]
            self.assertIsInstance(request, functions.messages.GetMessagesViewsRequest)
            self.assertTrue(request.increment)
            self.assertEqual(request.id, expected)

    async def test_short_flood_wait_retries_subscription_then_pauses_before_views(self):
        peer = channel(10, 'Новости', broadcast=True, access_hash=100)
        client = AsyncMock(side_effect=[FloodWaitError(None, capture=3), SimpleNamespace(chats=[peer])])
        calls = []
        async def wait(seconds):
            calls.append(('flood', seconds))
            return False
        async def after():
            calls.append(('joined', client.await_count))
            return False
        async def views(*args):
            calls.append(('views', client.await_count))
            return 0
        with patch.object(channels, 'view_after_join', new=views):
            result = await channels.ChannelJoiner._join(client, 'invite', 'invitation',
                                                         {'wait_short_flood': wait, 'after_join': after})
        self.assertEqual(result, ('ok', 'вошёл'))
        self.assertEqual(calls, [('flood', 3), ('joined', 2), ('views', 2)])

    async def test_optional_view_failure_keeps_successful_join(self):
        peer = channel(10, 'Новости', broadcast=True, access_hash=100)
        client = AsyncMock(return_value=SimpleNamespace(chats=[peer]))
        client.get_messages.side_effect = OSError('offline')
        self.assertEqual(await channels.ChannelJoiner._join(client, 'invite', 'invitation'), ('ok', 'вошёл'))
        client.assert_awaited_once()
