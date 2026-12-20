import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

import cs3bet


class PickemTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.enterContext(patch.object(cs3bet, 'PICKEM_FILE', Path(directory.name) / 'history.json'))
        self.call = self.enterContext(patch.object(cs3bet, 'call', new_callable=AsyncMock))
        self.success = (200, {'success': True, 'data': {'campaign': '2026'}})
        self.call.return_value = self.success
        app = web.Application()
        self.ids = {'one': 123, 'two': 456}
        cs3bet.make_handlers(lambda: self.ids, app, lambda: self.ids)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def submit(self, repeat=False):
        response = await self.client.post('/api/cs3bet/pickem/one', json={'repeat_saved': repeat})
        return await response.json()

    async def test_order_history_and_repeat(self):
        self.assertTrue((await self.submit())['ok'])
        put, confirm = self.call.await_args_list
        self.assertEqual(put.args[2:4], ('PUT', '/api/pickem/picks'))
        players = [393,388,437,380,378,396,400,394,390,403,397,438,384,383,401,381,458,435,416,468]
        self.assertEqual(put.args[4], {'picks': [{'position': i, 'player_id': p}
                                                for i, p in enumerate(players, 1)]})
        self.assertEqual(confirm.args[2:], ('POST', '/api/pickem/confirm', None))
        self.assertTrue((await self.submit())['skipped'])
        self.assertEqual(self.call.await_count, 2)
        self.assertTrue((await self.submit(True))['ok'])
        self.assertEqual(self.call.await_count, 4)
        self.ids['renamed'] = self.ids.pop('one')
        history = await self.client.get('/api/cs3bet/pickem')
        self.assertEqual(await history.json(), {'confirmed': ['renamed']})

    async def test_failures_do_not_mark_success(self):
        for result in [(200, {}), (400, {'success': True}), (200, {'success': False}),
                       (200, {'success': True, 'data': {'campaign': '2027'}})]:
            self.call.return_value = result
            self.assertIn('Прогноз', (await self.submit())['error'])
        self.assertEqual(self.call.await_count, 4)
        self.call.side_effect = [self.success, (200, {'success': False}), self.success, self.success]
        self.assertIn('Подтверждение', (await self.submit())['error'])
        self.assertEqual(await self.submit(), {'ok': True})
