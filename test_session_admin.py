import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from datetime import datetime, timezone
from unittest.mock import AsyncMock, patch
from session_admin import SessionAdmin
from account_security import AccountSecurity
from test_account_deploy import session_bytes
import main


class Request:
    def __init__(self, data): self.data=data
    async def json(self): return self.data


class SessionAdminTests(unittest.IsolatedAsyncioTestCase):
    async def test_reset_keeps_current_and_verifies_remaining_authorizations(self):
        from telethon import functions
        current, other = NS(current=True), NS(current=False)
        client = AsyncMock(side_effect=[NS(authorizations=[current, other]), True, NS(authorizations=[current])])
        client.is_connected = lambda: True
        client.session = self.source.client.session
        self.source.client = client
        response = await self.manager.reset_other_sessions(Request({'name': 'imported'}))
        self.assertEqual(response.status, 200)
        self.assertTrue(isinstance(client.await_args_list[1].args[0], functions.auth.ResetAuthorizationsRequest))
        self.assertEqual(self.security.state['accounts']['imported']['session_count'], 1)

    async def asyncSetUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name)
        for folder in ['Account','Session','temp']:(self.root/folder).mkdir()
        self.source=NS(name='imported',me=NS(id=123,phone='79991234567'))
        self.source.client=NS(session=NS(auth_key=NS(key=b'old')),get_me=AsyncMock(return_value=self.source.me))
        async def messages(*args,**kwargs):
            if kwargs.get('min_id') is not None:
                return [NS(id=2,date=datetime.now(timezone.utc),out=False,message='Login code: 12345. Do not share.')]
            return [NS(id=1)]
        self.source.client.get_messages=messages
        self.accounts={'imported':self.source}
        self.security=AccountSecurity(self.root,lambda:self.accounts)
        self.new=None
        def factory(path,*args,**kwargs):
            Path(path+'.session').write_bytes(session_bytes())
            self.new=NS(session=NS(auth_key=NS(key=b'new'),close=lambda:None),connect=AsyncMock(),disconnect=AsyncMock(),send_code_request=AsyncMock(return_value=NS(phone_code_hash='hash')),sign_in=AsyncMock(),get_me=AsyncMock(return_value=self.source.me))
            return self.new
        async def connect():
            for file in (self.root/'Account').glob('*.json'):
                self.accounts[file.stem]=NS(name=file.stem,me=self.source.me,client=self.new)
        async def retire(source):self.accounts.pop(source.name)
        self.retire=AsyncMock(side_effect=retire)
        self.manager=SessionAdmin(self.root,lambda:self.accounts,self.security,connect,self.retire,factory)

    async def asyncTearDown(self):
        await self.manager.close();self.temp.cleanup()

    async def test_reissue_preserves_identity_and_marks_new_key(self):
        await self.manager.replace(self.source)
        self.source.client.get_me.assert_not_awaited()
        self.retire.assert_awaited_once_with(self.source)
        new=next(iter(self.accounts.values()))
        self.assertTrue(self.manager.owned(new))
        self.assertFalse(self.manager.owned(self.source))
        self.new.sign_in.assert_awaited_once_with(phone='79991234567',code='12345',phone_code_hash='hash')
        self.assertEqual(self.security.suspended,set())
        restarted=SessionAdmin(self.root,lambda:self.accounts,self.security,None,None)
        self.assertTrue(restarted.owned(new))
        new.client.session.auth_key.key=b'replaced-external-key'
        self.assertFalse(restarted.owned(new))

    async def test_imported_reissue_reports_live_stages_and_history(self):
        self.source.automatic_security = False
        requesting = asyncio.Event()
        continue_request = asyncio.Event()
        factory = self.manager.factory

        def held_factory(*args, **kwargs):
            client = factory(*args, **kwargs)

            async def send_code(*args, **kwargs):
                requesting.set()
                await continue_request.wait()
                return NS(phone_code_hash='hash')

            client.send_code_request = send_code
            return client

        self.manager.factory = held_factory
        with patch('session_admin.is_builtin_admin', return_value=True):
            response = await self.manager.start_imported(Request({
                'names': ['imported'], 'reissue': True, 'enable_2fa': False}))
        self.assertEqual(response.status, 200)
        await asyncio.wait_for(requesting.wait(), 1)
        result = self.manager.job['results']['imported']
        self.assertEqual(result['stage'], 'Запрашиваю код')
        self.assertIn('Подключаю новую сессию', result['steps'])
        continue_request.set()
        await asyncio.wait_for(self.manager.task, 2)
        self.assertEqual(result['stage'], 'Готово: новая сессия работает')
        self.assertLess(result['steps'].index('Ожидаю код'),
                        result['steps'].index('Проверяю код'))
        self.assertLess(result['steps'].index('Проверяю код'),
                        result['steps'].index('Сохраняю новую сессию'))

    async def test_import_stage_records_elapsed_seconds(self):
        result = {}
        with patch('session_admin.time.monotonic', side_effect=[100, 103.5]):
            self.manager.import_stage(result, 'Запрашиваю код')
            self.manager.import_stage(result, 'Ожидаю код')
        self.assertEqual(result['step_seconds'], [3.5, None])

    async def test_import_progress_reports_time_for_current_stage_only(self):
        self.manager.job = {'imported': True, 'running': True, 'current': 'imported',
                            'results': {'imported': {'_stage_started': 100, '_job_started': 90}}}
        with patch('session_admin.is_builtin_admin', return_value=True), patch(
                'session_admin.time.monotonic', return_value=104):
            response = await self.manager.imported_progress(Request({}))
        self.assertIn('"stage_elapsed": 4', response.text)
        self.manager.job['running'] = False
        with patch('session_admin.is_builtin_admin', return_value=True), patch(
                'session_admin.time.monotonic', return_value=200):
            response = await self.manager.imported_progress(Request({}))
        self.assertIn('"stage_elapsed": null', response.text)

    async def test_reissue_uses_source_proxy_and_persists_it(self):
        import json
        proxy_url = 'http://user:password@127.0.0.1:3128'
        self.source.proxy_url = proxy_url
        factory = self.manager.factory
        options = {}
        def capture(path, *args, **kwargs):
            options.update(kwargs)
            return factory(path, *args, **kwargs)
        self.manager.factory = capture
        await self.manager.replace(self.source)
        self.assertEqual(options['proxy'], ('http', '127.0.0.1', 3128, True, 'user', 'password'))
        new_name = next(iter(self.accounts))
        config = json.loads((self.root / 'Account' / (new_name + '.json')).read_text())
        self.assertEqual(config['proxy'], proxy_url)

    async def test_protection_logs_out_only_source_after_new_session_is_confirmed(self):
        self.source.client.log_out = AsyncMock(return_value=True)
        result = {}
        self.manager.job = {'imported': True, 'results': {'imported': result}}
        await self.manager.replace(self.source, protect_new=True)
        self.source.client.log_out.assert_awaited_once_with()
        self.retire.assert_awaited_once_with(self.source)
        self.assertTrue(result['new_session'])
        self.assertTrue(result['protected'])
        self.assertEqual(self.new.sign_in.await_count, 1)

    async def test_successful_logout_with_removed_session_finishes_reissue(self):
        async def log_out():
            self.source.client.session = None
            return True

        self.source.client.log_out = AsyncMock(side_effect=log_out)
        result = {}
        self.manager.job = {'imported': True, 'results': {'imported': result}}
        self.manager.retire = main.retire_replaced_account
        with patch.multiple(
                main, BASE_DIR=self.root, ACCOUNT_DIR=self.root / 'Account',
                SESSION_DIR=self.root / 'Session', ACCOUNTS=self.accounts,
                ACCOUNT_FLAGS=None, ACCOUNT_LEAVE_JOBS={}, INDEX={},
                ACCOUNT_PROFILE_CACHE={}, ACCOUNT_PHOTOS={}, CACHE={}):
            await self.manager.replace(self.source, protect_new=True)
        self.assertTrue(result['protected'])
        self.assertEqual(result['stage'], 'Готово: новая сессия работает')
        self.assertNotIn('imported', self.accounts)
        self.assertEqual(len(self.accounts), 1)

    async def test_restart_archives_old_config_left_by_logout_error(self):
        config = self.root / 'Account' / 'imported.json'
        config.write_text('{"app_id": 2040}')
        self.manager.records['imported'] = {'status': 'Не перевыпущена: AttributeError'}
        self.manager.save()
        self.accounts.clear()
        self.assertEqual(self.manager.recover_failed_retirements(), ['imported'])
        self.assertFalse(config.exists())
        self.assertEqual(len(list((self.root / 'security' / 'retired' / 'imported').glob('imported.json.*'))), 1)
        self.assertEqual(self.manager.recover_failed_retirements(), [])
        self.assertEqual(self.manager.records['imported']['status'],
                         'Исходная запись убрана после завершения сессии')

    async def test_restart_keeps_source_when_session_file_still_exists(self):
        config = self.root / 'Account' / 'imported.json'
        session = self.root / 'Session' / 'imported.session'
        config.write_text('{"app_id": 2040}')
        session.write_bytes(b'session')
        self.manager.records['imported'] = {'status': 'Не перевыпущена: AttributeError'}
        self.accounts.clear()
        self.assertEqual(self.manager.recover_failed_retirements(), [])
        self.assertTrue(config.exists())

    async def test_failed_logout_keeps_source_available_and_reports_failure(self):
        self.source.client.log_out = AsyncMock(return_value=False)
        result = {}
        self.manager.job = {'imported': True, 'results': {'imported': result}}
        with self.assertRaisesRegex(RuntimeError, 'LogoutNotConfirmed'):
            await self.manager.replace(self.source, protect_new=True)
        self.retire.assert_not_awaited()
        self.assertIn('imported', self.accounts)
        self.assertTrue(result['new_session'])
        self.assertEqual(result['protection_error'], 'RuntimeError')

    async def test_pre_reissue_cleanup_preserves_panel_sessions(self):
        from telethon import functions
        current = NS(current=True, hash=101)
        other_panel = NS(current=False, hash=202)
        external = NS(current=False, hash=303)
        self.source.client = AsyncMock(side_effect=[
            NS(authorizations=[current, other_panel, external]),
            True,
            NS(authorizations=[current, other_panel]),
        ])
        self.source.client.is_connected = lambda: True
        peer = NS(name='second', me=NS(id=123))
        peer.client = AsyncMock(return_value=NS(authorizations=[
            NS(current=True, hash=202), NS(current=False, hash=101), external]))
        peer.client.is_connected = lambda: True
        self.accounts['second'] = peer
        result = {'other_sessions_closed': 0, 'other_sessions_checked': False}
        await self.manager.close_other_sessions_before_reissue(self.source, result)
        self.assertTrue(result['other_sessions_checked'])
        self.assertEqual(result['other_sessions_closed'], 1)
        resets = [call.args[0] for call in self.source.client.await_args_list
                  if isinstance(call.args[0], functions.account.ResetAuthorizationRequest)]
        self.assertEqual([reset.hash for reset in resets], [303])

    async def test_pre_reissue_cleanup_stops_when_panel_session_unavailable(self):
        self.source.client = AsyncMock(return_value=NS(authorizations=[NS(current=True, hash=101)]))
        self.source.client.is_connected = lambda: True
        peer = NS(name='second', me=NS(id=123), client=NS(is_connected=lambda: False))
        self.accounts['second'] = peer
        result = {'other_sessions_closed': 0, 'other_sessions_checked': False}
        with self.assertRaisesRegex(RuntimeError, 'PanelSessionUnavailable'):
            await self.manager.close_other_sessions_before_reissue(self.source, result)
        self.assertEqual(self.source.client.await_count, 1)
        self.assertFalse(result['other_sessions_checked'])

    async def test_other_session_cleanup_requires_reissue(self):
        with patch('session_admin.is_builtin_admin', return_value=True):
            response = await self.manager.start_imported(Request({
                'names': ['imported'], 'reissue': False, 'close_others': True}))
        self.assertEqual(response.status, 400)
        self.assertIsNone(self.manager.task)

    async def test_other_sessions_close_before_reissue_starts(self):
        events = []
        async def close_others(source, result):
            events.append('close_others')
            result['other_sessions_checked'] = True
        async def replace(source, **options):
            events.append('replace')
        self.manager.close_other_sessions_before_reissue = AsyncMock(side_effect=close_others)
        self.manager.replace = AsyncMock(side_effect=replace)
        job = {'imported': True, 'running': True, 'results': {'imported': {}},
               'done': 0, 'errors': 0, 'remaining': 1, 'needs_password': 0}
        await self.manager.run(names=['imported'], imported_job=job, reissue=True,
                               enable_2fa=False, close_others=True)
        self.assertEqual(events, ['close_others', 'replace'])

    async def test_different_account_does_not_retire_source(self):
        factory=self.manager.factory
        def different(*args,**kwargs):
            result=factory(*args,**kwargs)
            result.get_me=AsyncMock(return_value=NS(id=999))
            return result
        self.manager.factory=different
        with self.assertRaises(RuntimeError):await self.manager.replace(self.source)
        self.retire.assert_not_awaited()
        self.assertIn('imported',self.accounts)
        self.assertEqual(list((self.root/'Account').glob('*.json')),[])
        self.assertEqual(self.security.suspended,set())

    async def test_unknown_2fa_waits_without_retiring(self):
        from telethon.errors import SessionPasswordNeededError
        factory=self.manager.factory
        def protected(*args,**kwargs):
            result=factory(*args,**kwargs)
            result.sign_in.side_effect=SessionPasswordNeededError(None)
            return result
        self.manager.factory=protected
        await self.manager.replace(self.source)
        self.assertIn('imported',self.manager.pending)
        self.assertIn('imported',self.security.suspended)
        self.retire.assert_not_awaited()
        self.new.sign_in.side_effect=None
        response=await self.manager.password(Request({'name':'imported','password':'current-password'}))
        self.assertEqual(response.status,200)
        self.retire.assert_awaited_once()
        self.assertEqual(self.security.suspended,set())

    async def test_single_selection_never_processes_other_accounts(self):
        other=NS(name='other',me=NS(id=456),client=self.source.client)
        self.accounts['other']=other
        self.manager.replace=AsyncMock()
        response=await self.manager.start_one(Request({'name':'other'}))
        self.assertEqual(response.status,200)
        await self.manager.task
        self.manager.replace.assert_awaited_once_with(other)
        self.assertEqual(self.manager.job['account'],'other')

    async def test_invalid_selection_never_falls_back_to_bulk(self):
        for data,status in [({'name':'missing'},404),({'name':''},400),({'name':None},400),([],400)]:
            response=await self.manager.start(Request(data))
            self.assertEqual(response.status,status)
            self.assertIsNone(self.manager.task)

    async def test_single_endpoint_requires_explicit_account(self):
        response=await self.manager.start_one(Request({}))
        self.assertEqual(response.status,400)
        self.assertIsNone(self.manager.task)

    async def test_single_reissue_can_replace_owned_session_after_confirmation(self):
        self.manager.mark_owned(self.source)
        response = await self.manager.start_one(Request({'name': 'imported'}))
        self.assertEqual(response.status, 409)
        self.manager.replace = AsyncMock()
        response = await self.manager.start_one(Request({'name': 'imported', 'confirmed_reissue': True}))
        self.assertEqual(response.status, 200)
        await self.manager.task
        self.manager.replace.assert_awaited_once_with(self.source, force=True)

    async def test_bulk_still_processes_all_external_accounts(self):
        other=NS(name='other',me=NS(id=456),client=self.source.client)
        self.accounts['other']=other
        self.manager.replace=AsyncMock()
        response=await self.manager.start(Request({}))
        self.assertEqual(response.status,200)
        await self.manager.task
        self.assertEqual([call.args[0].name for call in self.manager.replace.await_args_list],['imported','other'])

    async def test_parallel_reissue_rejected(self):
        import asyncio
        blocker=asyncio.Event()
        self.manager.replace=AsyncMock(side_effect=lambda source: None)
        async def wait(source):await blocker.wait()
        self.manager.replace.side_effect=wait
        await self.manager.start(Request({'name':'imported'}))
        response=await self.manager.start(Request({'name':'imported'}))
        self.assertEqual(response.status,409)
        blocker.set()
        await self.manager.task

    async def test_inspect_is_read_only_and_preserves_retry_deadline(self):
        from telethon import functions
        self.source.client.is_connected=lambda:True
        self.source.client=type('Inspectable',(),{
            'session':self.source.client.session,
            'is_connected':lambda obj:True,
            '__call__':AsyncMock(return_value=NS(authorizations=[NS(current=True,device_model='Test',app_name='Panel',date_created=datetime.now(timezone.utc)),NS(current=False)]))})()
        self.security.state={'accounts':{'imported':{'next_sessions_check':9999999999,'session_count':1}}}
        response=await self.manager.inspect(Request({'name':'imported'}))
        self.assertEqual(response.status,200)
        import json
        result=json.loads(response.text)
        self.assertEqual(result['count'],2)
        self.assertEqual(len(result['authorizations']),2)
        self.assertEqual(self.security.state['accounts']['imported']['next_sessions_check'],9999999999)
        self.assertEqual(self.security.info('imported')['session_count'],2)
        calls=self.source.client.__call__.await_args_list
        self.assertEqual(len(calls),1)
        self.assertIsInstance(calls[0].args[0],functions.account.GetAuthorizationsRequest)

    async def test_inspect_failure_does_not_fabricate_fresh_result(self):
        self.source.client=type('Broken',(),{'is_connected':lambda obj:True,'__call__':AsyncMock(side_effect=TimeoutError())})()
        self.security.state={'accounts':{'imported':{'session_count':2,'sessions_checked_at':123}}}
        response=await self.manager.inspect(Request({'name':'imported'}))
        self.assertEqual(response.status,503)
        self.assertEqual(self.security.info('imported')['session_count'],2)
        self.assertEqual(self.security.info('imported')['sessions_checked_at'],123)

if __name__=='__main__':unittest.main()
