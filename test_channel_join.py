import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from telethon.errors import FloodWaitError
from telethon.tl import functions, types

import channels
import dashboard


def channel(identity, title, **fields):
    return types.Channel(id=identity, title=title, photo=types.ChatPhotoEmpty(),
                         date=datetime.now(timezone.utc), **fields)


class JoinViewsTests(unittest.IsolatedAsyncioTestCase):
    async def test_maximum_reuses_membership_for_plan_with_explicit_autopilot_filter(self):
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
            self.assertEqual(await response.json(), {'count': 1})
            data.update(count=1, delay_from=5, delay_to=5)
            response = await http.post('/api/channels/plan', json=data)
            self.assertEqual(response.status, 200)
            plan = await response.json()
            self.assertEqual([item['account'] for item in plan['items']], ['pilot_free'])
            joiner._subscribed.assert_awaited_once()

            data['link'] = 'https://t.me/another'
            response = await http.post('/api/channels/plan', json=data)
            self.assertEqual(response.status, 200)
            self.assertEqual(joiner._subscribed.await_count, 2)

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
