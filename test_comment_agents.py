import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from telethon import types

from automatic import Monitor, utc_now
from comment_agents import CommentAgents


class CommentAgentTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.channel = 'https://t.me/cs2lab'
        self.message = types.Message(42, types.PeerChannel(10), date=utc_now(), message='Falcons выиграли 2:0')
        self.telegram = SimpleNamespace(get_input_entity=AsyncMock(return_value='peer'),
                                        get_messages=AsyncMock(return_value=self.message),
                                        send_message=AsyncMock(return_value=SimpleNamespace(id=11)))
        self.accounts = {'lena': {'id': 42, 'client': self.telegram, 'label': 'Лена'}}
        self.agents = CommentAgents(self.root, self.accounts.copy, asyncio.Semaphore(2))
        self.agents.generate = AsyncMock(return_value='фальконс сегодня разнесли')
        app = web.Application()
        self.agents.register(app)
        self.http = await self.enterAsyncContext(TestClient(TestServer(app)))
        self.path = '/api/automatic/agents'
        self.config = {'account': 'lena', 'channels': ['@CS2LAB', self.channel], 'style': 'пиши строчными',
                       'probability': 100, 'enabled': True}

    async def create(self):
        response = await self.http.post(self.path, json=self.config)
        self.assertEqual(response.status, 200)
        return await response.json()

    async def test_test_comment_targets_the_discussion_and_requires_eligible_account(self):
        response = await self.http.post(self.path, json={**self.config, 'account': 'unverified'})
        self.assertEqual(response.status, 400)
        agent = await self.create()
        self.assertEqual(agent['channels'], [self.channel])
        response = await self.http.post(self.path + '/test', json={'agent': agent['id'], 'link': self.channel + '/42'})
        self.assertEqual(response.status, 200)
        self.telegram.send_message.assert_awaited_once_with('peer', 'фальконс сегодня разнесли',
                                                            comment_to=42, parse_mode=None, link_preview=False)
        self.assertEqual(self.agents.generate.await_args.args[1]['post'], 'Falcons выиграли 2:0')
        self.accounts.clear()
        response = await self.http.post(self.path + '/test', json={'agent': agent['id'], 'link': self.channel + '/42'})
        self.assertEqual(response.status, 400)
        self.assertEqual(self.telegram.send_message.await_count, 1)

    async def test_discovered_post_publishes_once_and_agents_survive_restart(self):
        agent = await self.create()
        monitor = Monitor(self.root / 'monitor.json', lambda: {'lena': self.telegram})
        monitor.state.update(active=True, channel=self.channel, last_post_id=41)
        monitor.new_messages = AsyncMock(return_value=[self.message])
        monitor.on_publication = self.agents.new_publication
        await monitor.refresh()
        await asyncio.gather(*self.agents.tasks.values())
        await monitor.refresh()
        self.telegram.send_message.assert_awaited_once()
        saved = CommentAgents(self.root, self.accounts.copy, asyncio.Semaphore(2))
        self.assertEqual(saved.agents[agent['id']]['last']['message_id'], 11)
        response = await self.http.put(self.path + '/' + agent['id'], json={**self.config, 'probability': 0})
        self.assertEqual(response.status, 200)
        self.agents.new_publication(self.channel, {'post_id': 43, 'post_text': 'Следующая новость'})
        self.assertFalse(self.agents.tasks)

    async def test_build_style_uses_the_examples(self):
        examples = ['первая карта огонь', 'ну и какие шансы теперь']
        response = await self.http.post(self.path + '/style', json={'examples': examples})
        self.assertEqual(response.status, 200)
        self.assertEqual((await response.json())['style'], 'фальконс сегодня разнесли')
        self.assertEqual(self.agents.generate.await_args.args[1], {'examples': examples})

    async def test_delayed_comment_keeps_its_due_time_after_restart(self):
        response = await self.http.post(self.path, json={**self.config, 'delay_min': 1000, 'delay_max': 500})
        self.assertEqual(response.status, 400)
        self.config.update(delay_min=500, delay_max=1000)
        agent = await self.create()
        post = {'post_id': 42, 'post_text': 'Falcons выиграли'}
        with (patch('comment_agents.time', SimpleNamespace(time=lambda: 1000)),
              patch('comment_agents.random.randint', return_value=750) as choose):
            self.agents.new_publication(self.channel, post)
            await asyncio.sleep(0)
            self.telegram.send_message.assert_not_awaited()
            self.assertEqual(next(iter(self.agents.pending.values()))['due'], 1750)
            choose.assert_called_once_with(500, 1000)
            await self.agents.cancel(preserve_pending=True)
        restored = CommentAgents(self.root, self.accounts.copy, asyncio.Semaphore(2))
        restored.generate = self.agents.generate
        self.assertEqual(restored.agents[agent['id']]['delay_min'], 500)
        with patch('comment_agents.time', SimpleNamespace(time=lambda: 1750)):
            restored.resume([self.channel])
            await asyncio.gather(*restored.tasks.values())
        self.telegram.send_message.assert_awaited_once()
        self.assertFalse(restored.pending)

    async def test_stopping_channel_clears_delayed_comments(self):
        self.config.update(delay_min=500, delay_max=500)
        await self.create()
        self.agents.new_publication(self.channel, {'post_id': 42, 'post_text': 'Следующая публикация'})
        await self.agents.cancel(self.channel)
        self.agents.resume([self.channel])
        self.assertFalse(self.agents.tasks)
        self.assertFalse(self.agents.pending)
        self.telegram.send_message.assert_not_awaited()
