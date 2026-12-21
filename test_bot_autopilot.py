import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import AsyncMock, patch

import automatic
import automatic_multi
import panel_auth


class BotAutopilotTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.bot = panel_auth.Login(root, None, lambda k: '1' if k == 'PANEL_ADMIN_IDS' else '')
        self.addCleanup(self.bot.db.close)
        self.bot.api = AsyncMock()
        self.hub = automatic_multi.Hub(root, lambda: {})
        self.bot.autopilot_status = self.hub.bot_status
        self.mon = automatic.Monitor(root / 'test.json', lambda: {})
        self.mon.state.update(channel='https://t.me/example', active=True, execute_plan=True)
        self.hub.monitors['test'] = self.mon
        self.now = automatic.utc_now()
        self.enterContext(patch('automatic_multi.utc_now', return_value=self.now))

    def post(self, ident):
        return dict(post_id=ident, post_date=self.now.isoformat(), samples=[], execution={
            'views': dict(target=3, actions=[dict(status='done'), dict(status='error'),
                                            dict(status='pending', due=(self.now+timedelta(seconds=61)).isoformat())]),
            'reactions': dict(target=1, actions=[dict(status='done')]),
            'reposts': dict(target=2, actions=[dict(status='pending', due=self.now.isoformat())]),
        })

    async def test_report_and_refresh(self):
        self.mon.state['posts'] = [self.post(i) for i in range(1, 8)]
        self.mon.state['posts'].extend([dict(self.post(8), missing=True),
                                       dict(self.post(9), post_date=(self.now-timedelta(days=5)).isoformat())])
        await self.bot.handle('1', 'autopilot')
        method, payload = self.bot.api.await_args
        self.assertEqual(method, ('sendMessage',))
        for value in ('Активные посты: 7', 'https://t.me/example/7', '1/3', 'через 00:01:01',
                      'ошибок: 1', '1/1</b> · готово', '0/2</b> · в очереди', 'Страница 1/2'):
            self.assertIn(value, payload['text'])
        self.assertNotIn('пост №1<', payload['text'])
        self.assertEqual(payload['reply_markup']['inline_keyboard'][0][-1]['callback_data'], 'autopilot:1')
        self.mon.state['active'] = False
        await self.bot.handle('1', 'autopilot:1', 42)
        method, payload = self.bot.api.await_args
        self.assertEqual(method, ('editMessageText',))
        self.assertEqual(payload['message_id'], 42)
        self.assertIn('пост №1<', payload['text'])
        self.assertIn('пауза', payload['text'])
        self.assertNotIn('через', payload['text'])
        self.mon.state['posts'].clear()
        await self.bot.handle('1', 'autopilot:1', 42)
        self.assertIn('нет активных постов', self.bot.api.await_args.kwargs['text'])

    async def test_owner_only(self):
        for command in ('autopilot', 'autopilot:0'):
            self.assertEqual(await self.bot.handle('2', command, 42), 'Нет доступа')
        self.bot.api.assert_not_awaited()

    async def test_health_needs_success_in_current_process(self):
        import asyncio
        from types import SimpleNamespace
        client = SimpleNamespace(get_input_entity=AsyncMock(), get_messages=AsyncMock(return_value=[]))
        self.hub.clients = self.mon.clients = lambda: {'reader': client}
        self.mon.task = asyncio.current_task()
        self.mon.state.update(checked_at=self.now.isoformat(), error='')
        self.assertIn('ждём первое чтение', self.hub.bot_status(0)[0])
        await self.mon.refresh()
        self.assertIn('🟢 готов', self.hub.bot_status(0)[0])
        self.mon.state['execute_plan'] = False
        self.assertIn('только наблюдение', self.hub.bot_status(0)[0])
        self.mon.last_discovery_success -= 15
        self.assertIn('задержка', self.hub.bot_status(0)[0])
        client.get_messages.side_effect = RuntimeError('test error')
        await self.mon.refresh()
        text = self.hub.bot_status(0)[0]
        self.assertIn('ошибка мониторинга', text)
        self.assertNotIn('test error', text)
        self.mon.discovery_after = automatic.monotonic() + 30
        self.assertIn('пауза Telegram', self.hub.bot_status(0)[0])
        self.mon.discovery_after = 0
        self.hub.clients = lambda: {}
        self.assertIn('нет подключения', self.hub.bot_status(0)[0])
        self.mon.task = None
        self.assertIn('мониторинг остановлен', self.hub.bot_status(0)[0])
        self.mon.state['active'] = False
        self.assertIn('выключен', self.hub.bot_status(0)[0])

    async def test_health_pages_without_posts(self):
        for i in range(10):
            mon = automatic.Monitor(self.mon.storage.parent / f'{i}.json', lambda: {})
            mon.state.update(channel=f'https://t.me/channel{i}', active=False)
            self.hub.monitors[str(i)] = mon
        text, page, pages = self.hub.bot_status(1)
        self.assertEqual((page, pages), (1, 2))
        self.assertIn('@channel9', text)
