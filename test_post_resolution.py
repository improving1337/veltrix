import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import posts


class PostResolutionTests(unittest.IsolatedAsyncioTestCase):
    async def test_view_retries_username_lookup_before_failing_account(self):
        client = AsyncMock(return_value=SimpleNamespace(views=[SimpleNamespace(views=123)]))
        client.get_entity.side_effect = [ValueError('No user has "bcgamegg" as username'),
                                         SimpleNamespace(id=1)]
        with patch('posts.asyncio.sleep', new_callable=AsyncMock) as sleep:
            state, note = await posts.ViewsJoiner._join(client, 'post', ('bcgamegg', 42))
        self.assertEqual(state, 'ok')
        self.assertEqual(note, 'Запрос выполнен (счётчик Telegram: 123)')
        self.assertEqual(client.get_entity.await_count, 2)
        sleep.assert_awaited_once()
        client.assert_awaited_once()

    async def test_persistent_lookup_failure_has_clear_account_status(self):
        client = AsyncMock()
        client.get_entity.side_effect = ValueError('No user has "bcgamegg" as username')
        with patch('posts.asyncio.sleep', new_callable=AsyncMock):
            state, note = await posts.ViewsJoiner._join(client, 'post', ('bcgamegg', 42))
        self.assertEqual((state, note),
                         ('err', 'Telegram не нашёл канал по username для этого аккаунта'))
        client.assert_not_awaited()
