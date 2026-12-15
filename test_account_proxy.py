import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import aiohttp
from telethon import TelegramClient

import main
from account_proxy import AccountProxy


class ProxyTests(unittest.IsolatedAsyncioTestCase):
    def test_invalid_addresses(self):
        for value in ('http://127.0.0.1:80', 'https://1.2.3.4:80', 'http://1.2.3.4',
                      'http://1.2.3.4:65536', 'http://user@1.2.3.4:80', None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                AccountProxy(value)

    async def test_save_and_remove_offline(self):
        client = SimpleNamespace(disconnect=AsyncMock(), set_proxy=Mock())
        account = main.Account('one', client)
        security = SimpleNamespace(lock=asyncio.Lock(), suspended=set())
        request = SimpleNamespace(match_info={'acc': 'one'}, json=AsyncMock())
        with tempfile.TemporaryDirectory() as tmp, patch.multiple(
                main, SECURITY=security, ACCOUNT_DIR=Path(tmp), ACCOUNTS={'one': account},
                connect_account=AsyncMock(return_value=False)):
            path = Path(tmp) / 'one.json'
            path.write_text('{"lang_code":"ru"}')
            request.json.return_value = {'proxy': 'http://user:secret@1.2.3.4:3128'}
            response = await main.api_account_proxy(request)
            self.assertNotIn('secret', response.text)
            self.assertEqual(json.loads(path.read_text())['veltrix_proxy'], client.account_proxy.url)
            client.set_proxy.assert_called_once_with(client.account_proxy.telegram)
            request.json.return_value = {'proxy': ''}
            await main.api_account_proxy(request)
            client.set_proxy.assert_called_with(None)
            self.assertEqual(json.loads(path.read_text()), {'lang_code': 'ru'})
            self.assertEqual(client.disconnect.await_count, 2)

    async def test_connect_credentials(self):
        requests = []
        async def handler(reader, writer):
            requests.append(await reader.readuntil(b'\r\n\r\n'))
            writer.write(b'HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n')
            await writer.drain()
            writer.close()

        async with await asyncio.start_server(handler, '127.0.0.1', 0) as server:
            port = server.sockets[0].getsockname()[1]
            proxy = AccountProxy(f'http://user:пароль@1.2.3.4:{port}')
            kind, _, *args = proxy.telegram
            client = TelegramClient(None, 1, 'test')
            connection = client._connection('1.2.3.4', 443, 1, loggers=client._log,
                                            proxy=(kind, '127.0.0.1', *args))
            sock = await connection._proxy_connect(timeout=3)
            sock.close()
            proxy.http['proxy'] = f'http://127.0.0.1:{port}'
            async with aiohttp.ClientSession() as session:
                async with session.get('http://example.invalid/', **proxy.http) as response:
                    self.assertEqual(response.status, 200)
            self.assertEqual(len(requests), 2)
            for request in requests:
                self.assertIn(b'Proxy-Authorization: ' + proxy.http['proxy_auth'].encode().encode(), request)
