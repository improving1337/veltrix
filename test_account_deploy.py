import asyncio
import io
import json
import sqlite3
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

from aiohttp import FormData, web
from aiohttp.test_utils import TestClient, TestServer
from telethon import errors

from account_deploy import AccountDeploy
from panel_users import IDENTITY

TEST_PROXY = 'http://proxyuser:password@127.0.0.1:3128'


def session_bytes():
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / 'sample.session'
        with sqlite3.connect(path) as db:
            db.execute('CREATE TABLE sessions (auth_key BLOB)')
            db.execute('INSERT INTO sessions VALUES (?)', (b'x' * 256,))
        return path.read_bytes()


class FakeClient:
    def __init__(self, path, api_id, api_hash, **kwargs):
        assert api_id == 2040
        assert api_hash == 'b18441a1ff607e10a989891a5462e627'
        assert kwargs['proxy'] == ('http', '127.0.0.1', 3128, True, 'proxyuser', 'password')
        Path(path + '.session').write_bytes(session_bytes())
        self.session = NS(close=lambda: None)
        self.connect = AsyncMock()
        self.disconnect = AsyncMock()
        self.send_code_request = AsyncMock(return_value=NS(phone_code_hash='private-hash'))
        self.get_me = AsyncMock(return_value=NS(id=1234))
        self.sign_in = AsyncMock()


class DeployTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        for name in ['Account', 'Session', 'temp']:
            (self.root / name).mkdir()
        self.accounts = {}
        self.now = 100
        self.connect = AsyncMock(return_value=(1, 1))
        self.proxy_check = AsyncMock(return_value=True)
        self.deploy = AccountDeploy(self.root, lambda: self.accounts, self.connect,
                                    client_factory=FakeClient, clock=lambda: self.now,
                                    proxy_check=self.proxy_check)
        self.identity = ("admin", None)

        @web.middleware
        async def panel_identity(request, handler):
            request[IDENTITY] = self.identity
            return await handler(request)

        app = web.Application(middlewares=[panel_identity])
        self.deploy.register(app)
        self.http = TestClient(TestServer(app))
        await self.http.start_server()

    async def asyncTearDown(self):
        await self.deploy.shutdown()
        await self.http.close()
        self.temp.cleanup()

    async def post(self, path, data):
        if path == 'phone' and 'proxy' not in data:
            data = {**data, 'proxy': TEST_PROXY}
        response = await self.http.post('/api/deploy/' + path, json=data)
        return response, await response.json()

    async def login(self):
        response, body = await self.post('phone', {'phone': '+79991234567'})
        self.assertEqual(response.status, 200)
        self.assertNotIn('private-hash', json.dumps(body))
        return body['token']

    async def test_unreachable_proxy_blocks_code_request(self):
        self.proxy_check.return_value = False
        response, body = await self.post('phone', {'phone': '+79991234567'})
        self.assertEqual(response.status, 503)
        self.assertIn('Прокси', body['error'])
        self.assertEqual(self.deploy.pending, {})

    async def test_phone_code_login_persists_public_api(self):
        token = await self.login()
        response, body = await self.post('verify', {'token': token, 'code': '12345'})
        self.assertEqual(response.status, 200)
        self.assertEqual(body['stage'], 'done')
        config = json.loads((self.root / 'Account/phone_1234.json').read_text())
        self.assertEqual(config['app_id'], 2040)
        self.assertEqual(config['proxy'], TEST_PROXY)
        self.assertTrue((self.root / 'Session/phone_1234.session').exists())
        self.assertEqual(self.deploy.pending, {})
        self.connect.assert_awaited_once()

    async def test_existing_2fa_step_and_invalid_password_retry(self):
        token = await self.login()
        client = self.deploy.pending[token]['client']
        client.sign_in.side_effect = errors.SessionPasswordNeededError(None)
        response, body = await self.post('verify', {'token': token, 'code': '12345'})
        self.assertEqual(body, {'stage': 'password'})
        client.sign_in.side_effect = errors.PasswordHashInvalidError(None)
        response, body = await self.post('verify', {'token': token, 'password': 'wrong'})
        self.assertEqual(response.status, 400)
        client.sign_in.side_effect = None
        response, body = await self.post('verify', {'token': token, 'password': 'secret'})
        self.assertEqual(body['stage'], 'done')
        self.assertNotIn('secret', json.dumps(body))

    async def test_bad_code_retains_challenge(self):
        token = await self.login()
        self.deploy.pending[token]['client'].sign_in.side_effect = errors.PhoneCodeInvalidError(None)
        response, body = await self.post('verify', {'token': token, 'code': '12345'})
        self.assertEqual(response.status, 400)
        self.assertIn(token, self.deploy.pending)

    async def test_expiration_closes_client_and_deletes_temp(self):
        token = await self.login()
        item = self.deploy.pending[token]
        self.now += 601
        response, body = await self.post('verify', {'token': token, 'code': '12345'})
        self.assertEqual(response.status, 410)
        item['client'].disconnect.assert_awaited_once()
        self.assertFalse(item['directory'].exists())

    async def test_duplicate_identity_does_not_replace_files(self):
        token = await self.login()
        self.accounts['existing'] = NS(me=NS(id=1234))
        response, body = await self.post('verify', {'token': token, 'code': '12345'})
        self.assertEqual(response.status, 409)
        self.assertEqual(list((self.root / 'Session').iterdir()), [])

    async def test_phone_normalizes_spaces_parentheses_and_optional_plus(self):
        for value in ('1 234567', '1 (234) 567', '+1\u00a0(234) 567'):
            with self.subTest(value=value):
                response, body = await self.post('phone', {'phone': value})
                self.assertEqual(response.status, 200)
                pending = self.deploy.pending[body['token']]
                pending['client'].send_code_request.assert_awaited_once_with('+1234567')
                duplicate, _ = await self.post('phone', {'phone': '+1234567'})
                self.assertEqual(duplicate.status, 409)
                await self.post('cancel', {'token': body['token']})

    async def test_invalid_phone_and_cancel(self):
        response, body = await self.post('phone', {'phone': '../../bad'})
        self.assertEqual(response.status, 400)
        token = await self.login()
        response, body = await self.post('cancel', {'token': token})
        self.assertEqual(response.status, 200)
        self.assertFalse(self.deploy.pending)

    async def upload(self, filename, content, *, params=None, device=None, proxy=TEST_PROXY):
        form = FormData()
        form.add_field('file', content, filename=filename, content_type='application/octet-stream')
        if device is not None:
            form.add_field('device', json.dumps(device), filename=Path(filename).with_suffix('.json').name)
        if proxy is not None:
            form.add_field('proxy', proxy)
        response = await self.http.post('/api/deploy/session', data=form, params=params)
        return response, await response.json()

    async def test_session_upload_and_duplicate_rejected(self):
        response, body = await self.upload('sample.session', session_bytes())
        self.assertEqual(response.status, 200, body)
        config = json.loads((self.root / 'Account/sample.json').read_text())
        self.assertEqual(config['app_id'], 2040)
        self.assertEqual(config['proxy'], TEST_PROXY)
        response, body = await self.upload('sample.session', session_bytes())
        self.assertEqual(response.status, 409)

    async def test_plain_session_imports_companion_device_and_source(self):
        response, body = await self.upload('mobile.session', session_bytes(),
                                           params={'source': ' Мой архив '},
                                           device={'device': 'Pixel 8', 'sdk': 'Android 14',
                                                   'app_version': '10.0', 'app_id': 123, 'twoFA': 'ignored'})
        self.assertEqual(response.status, 200, body)
        config = json.loads((self.root / 'Account/mobile.json').read_text())
        self.assertEqual(config['device_model'], 'Pixel 8')
        self.assertEqual(config['system_version'], 'Android 14')
        self.assertEqual(config['app_version'], '10.0')
        self.assertEqual(config['import_source'], 'Мой архив')
        self.assertGreater(config['added_at'], 0)
        self.assertEqual(config['app_id'], 2040)
        self.assertNotIn('twoFA', config)

    async def test_invalid_session_not_imported(self):
        response, body = await self.upload('bad.session', b'not sqlite')
        self.assertEqual(response.status, 400)
        self.assertEqual(list((self.root / 'Session').iterdir()), [])

    async def test_proxy_required_for_phone_and_file_import(self):
        response = await self.http.post('/api/deploy/phone', json={'phone': '+79991234567'})
        self.assertEqual(response.status, 400)
        response, _ = await self.upload('missing.session', session_bytes(), proxy=None)
        self.assertEqual(response.status, 400)
        self.assertFalse((self.root / 'Account/missing.json').exists())

    async def test_background_import_returns_saved_accounts_before_connection_finishes(self):
        release = asyncio.Event()

        async def connect(*, max_parallel, on_attempt):
            self.assertEqual(max_parallel, 2)
            on_attempt('unrelated', True)
            await release.wait()
            on_attempt('sample', True)
            return 1, 1

        self.connect.side_effect = connect
        response, body = await self.upload('sample.session', session_bytes(), params={
            'background_connect': '1', 'parallel': '2'})
        self.assertEqual(response.status, 200, body)
        self.assertEqual(body['account'], 'sample')
        self.assertTrue((self.root / 'Session/sample.session').is_file())
        path = '/api/deploy/session/progress/' + body['connection_id']
        progress = await self.http.get(path)
        before = await progress.json()
        self.assertGreaterEqual(before.pop('elapsed'), 0)
        self.assertEqual(before, {'running': True, 'total': 1, 'checked': 0, 'connected': 0})
        release.set()
        await self.deploy.upload_connection_task
        progress = await self.http.get(path)
        after = await progress.json()
        self.assertGreaterEqual(after.pop('elapsed'), 0)
        self.assertEqual(after, {'running': False, 'total': 1, 'checked': 1, 'connected': 1})

    async def test_manual_security_for_plain_session_requires_builtin_admin(self):
        for identity, name in ((('admin', None), 'admin_import'), (('member', None), 'member_import')):
            self.identity = identity
            response, body = await self.upload(
                name + '.session', session_bytes(), params={'manual_security': '1'})
            self.assertEqual(response.status, 200, body)
            config = json.loads((self.root / 'Account' / (name + '.json')).read_text())
            self.assertIs(config.get('automatic_security', True), name == 'member_import')

    async def test_zip_imports_matching_device_and_disables_automatic_security(self):
        content = session_bytes()
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, 'w', compression=zipfile.ZIP_DEFLATED) as zipped:
            zipped.writestr('folder/sample.session', content)
            zipped.writestr('folder/sample.json', '{"device":"PC 64bit","sdk":"Windows 10"}')
            zipped.writestr('other/sample.json', '{"device":"Wrong match"}')
            zipped.writestr('../ignored.json', '{"automatic_security": true}')

        response, body = await self.upload('backup.zip', archive.getvalue())
        self.assertEqual(response.status, 200, body)
        self.assertEqual((self.root / 'Session/sample.session').read_bytes(), content)
        config = json.loads((self.root / 'Account/sample.json').read_text())
        self.assertIs(config['automatic_security'], False)
        self.assertEqual(config['device_model'], 'PC 64bit')
        self.assertEqual(config['system_version'], 'Windows 10')
        self.assertFalse((self.root / 'temp/ignored.json').exists())

    async def test_zip_requires_at_least_one_session(self):
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, 'w') as zipped:
            zipped.writestr('notes.txt', b'ignored')
        response, body = await self.upload('backup.zip', archive.getvalue())
        self.assertEqual(response.status, 400, body)
        self.assertEqual(list((self.root / 'Session').iterdir()), [])

    async def test_zip_imports_multiple_sessions_with_independent_results(self):
        archive = io.BytesIO()
        content = session_bytes()
        with zipfile.ZipFile(archive, 'w') as zipped:
            zipped.writestr('nested/one.session', content)
            zipped.writestr('broken.session', b'not SQLite')
            zipped.writestr('nested/ignored.json', b'ignored')
            zipped.writestr('two.session', content)
            zipped.writestr('duplicate/one.session', content)
        response, body = await self.upload('backup.zip', archive.getvalue())
        self.assertEqual(response.status, 200, body)
        self.assertEqual([item.get('account') for item in body['items']], ['one', None, 'two', None])
        self.assertEqual({path.name for path in (self.root / 'Session').iterdir()}, {'one.session', 'two.session'})
        self.connect.assert_awaited_once()

    async def test_zip_requires_builtin_admin(self):
        for identity in (None, ("operator", 1), ("admin", 1)):
            with self.subTest(identity=identity):
                self.identity = identity
                response, body = await self.upload('backup.ZIP', b'not parsed')
                self.assertEqual(response.status, 403, body)
        self.connect.assert_not_awaited()
        self.assertEqual(list((self.root / 'Session').iterdir()), [])
        response, body = await self.upload('sample.session', session_bytes())
        self.assertEqual(response.status, 200, body)


if __name__ == '__main__':
    unittest.main()
