"""Session provenance, inventory and sequential replacement of authorized accounts."""
import asyncio
import hashlib
import re
import secrets
import shutil
import string
import tempfile
import time
import uuid
from pathlib import Path
from datetime import datetime, timezone
from aiohttp import web
from telethon import TelegramClient, functions, errors
from account_language import SessionLanguages, session_language, session_system_language
from account_proxy import parse_proxy
from account_security import private_json, read_json
from account_deploy import publish_session
from panel_users import access, is_builtin_admin


def fingerprint(client):
    key = getattr(getattr(client.session, 'auth_key', None), 'key', None)
    return hashlib.sha256(key).hexdigest() if key else None


class SessionAdmin:
    def __init__(self, root, accounts, security, connect_new, retire, factory=TelegramClient):
        self.root, self.accounts, self.security = Path(root), accounts, security
        self.connect_new, self.retire, self.factory = connect_new, retire, factory
        self.path = self.root/'security'/'session_inventory.json'
        self.records = read_json(self.path)
        self.job = None
        self.task = None
        self.pending = {}
        self.date_tasks = {}
        self.date_semaphore = asyncio.Semaphore(4)
        self.languages = SessionLanguages(self.root / "Account", accounts, security.lock)
        self.lock = asyncio.Lock()

    def save(self):
        private_json(self.path, self.records)

    def recover_failed_retirements(self):
        """Archive source configs left behind by the old post-logout cleanup bug."""
        recovered = []
        for name, record in self.records.items():
            if (not isinstance(name, str) or Path(name).name != name or name in ('.', '..')
                    or not isinstance(record, dict)
                    or record.get('status') != 'Не перевыпущена: AttributeError'
                    or self.accounts().get(name) is not None):
                continue
            config = self.root / 'Account' / (name + '.json')
            session = self.root / 'Session' / (name + '.session')
            if not config.is_file() or session.exists():
                continue
            destination = self.root / 'security' / 'retired' / name
            destination.mkdir(parents=True, mode=0o700, exist_ok=True)
            shutil.move(str(config), destination / (config.name + '.' + uuid.uuid4().hex[:8]))
            journal = self.root / 'Session' / (name + '.session-journal')
            if journal.is_file():
                shutil.move(str(journal), destination / (journal.name + '.' + uuid.uuid4().hex[:8]))
            record['status'] = 'Исходная запись убрана после завершения сессии'
            recovered.append(name)
        if recovered:
            self.save()
        return recovered

    @staticmethod
    def import_stage(result, stage):
        if result is None:
            return
        now = time.monotonic()
        steps = result.setdefault('steps', [])
        if steps and steps[-1] == stage:
            return
        seconds = result.setdefault('step_seconds', [None] * len(steps))
        if steps and result.get('_stage_started') is not None:
            seconds[-1] = round(now - result['_stage_started'], 1)
        steps.append(stage)
        seconds.append(None)
        result['stage'] = stage
        result['_stage_started'] = now
        result.setdefault('_job_started', now)

    def owned(self, account):
        record = self.records.get(account.name, {})
        return bool(record.get('owned_key') and record['owned_key'] == fingerprint(account.client))

    def mark_owned(self, account):
        record = self.records.setdefault(account.name, {'received_at': time.time()})
        key = fingerprint(account.client)
        if not key:
            raise RuntimeError('MissingAuthorizationKey')
        record['owned_key'] = key
        self.save()

    async def call(self, operation):
        return await asyncio.wait_for(operation, 40)

    async def inventory(self, request):
        rows = []
        selected = request.query.get('name')
        for account in list(self.accounts().values()):
            if selected is not None and account.name != selected:
                continue
            record = self.records.setdefault(account.name, {'received_at': time.time()})
            me = account.me
            working = bool(me and (account.client.available() if callable(getattr(type(account.client), 'available', None))
                                   else account.client.is_connected()))
            if working:
                record['phone'], record['telegram_id'] = me.phone or '', str(me.id)
                if account.client.is_connected() and time.time()-record.get('checked_at', 0) > 60 and account.name not in self.date_tasks:
                    record['checked_at'] = time.time()
                    task = asyncio.create_task(self.refresh_date(account, record))
                    self.date_tasks[account.name] = task
                    task.add_done_callback(lambda task, name=account.name: self.date_tasks.pop(name, None))
            identity = str(me.id) if me else record.get('telegram_id')
            saved = self.security.passwords.get(identity, {})
            rows.append({'name': account.name, 'phone': getattr(me, 'phone', '') or record.get('phone', ''),
                         'owned': self.owned(account), 'working': working, 'language': session_language(account),
                         'system_language': session_system_language(account),
                         'password': saved.get('password') if access(request).owner else None, 'session_date': record.get('session_date'),
                         'received_at': record['received_at'],
                         'status': record.get('status', ''), 'needs_password': account.name in self.pending})
        self.save()
        return web.json_response({'items': rows, 'job': self.job, 'protection_enabled': self.security.state.get('enabled', True)}, headers={'Cache-Control': 'no-store'})

    async def refresh_date(self, account, record):
        async with self.date_semaphore:
            try:
                auths = await self.call(account.client(functions.account.GetAuthorizationsRequest()))
                current = next(a for a in auths.authorizations if a.current)
                record['session_date'] = current.date_created.isoformat()
                self.save()
            except Exception:
                pass

    async def inspect(self, request):
        return await self.inspect_sessions(request, reset=False)

    async def reset_other_sessions(self, request):
        return await self.inspect_sessions(request, reset=True)

    async def inspect_sessions(self, request, reset):
        data = await request.json()
        name = data.get('name') if isinstance(data, dict) else None
        if not isinstance(name, str) or not name:
            return web.json_response({'error': 'Укажите аккаунт'}, status=400)
        async with self.security.lock:
            account = self.accounts().get(name)
            if account is None:
                return web.json_response({'error': 'Аккаунт не найден'}, status=404)
            if not account.me or not (account.client.available() if callable(getattr(type(account.client), 'available', None))
                                      else account.client.is_connected()):
                return web.json_response({'error': 'Аккаунт не подключён'}, status=409)
            try:
                result = await self.call(account.client(functions.account.GetAuthorizationsRequest()))
                auths = result.authorizations
                if not any(a.current for a in auths):
                    raise RuntimeError('CurrentAuthorizationMissing')
                if reset and len(auths) > 1:
                    if not await self.call(account.client(functions.auth.ResetAuthorizationsRequest())):
                        raise RuntimeError('ResetNotConfirmed')
                    auths = (await self.call(account.client(functions.account.GetAuthorizationsRequest()))).authorizations
                    if len(auths) != 1 or not auths[0].current:
                        raise RuntimeError('ResetNotConfirmed')
            except Exception as exc:
                return web.json_response({'error': 'Проверка Telegram не выполнена: '+type(exc).__name__}, status=503)
            checked = time.time()
            record = self.security.state.setdefault('accounts', {}).setdefault(name, {})
            record.update(session_count=len(auths), sessions_checked_at=checked,
                          session_status='Осталась только текущая сессия' if len(auths)==1 else 'Есть другие авторизации Telegram')
            self.security.save()
            return web.json_response({'name': name, 'count': len(auths), 'owned': self.owned(account),
                                      'checked_at': checked,
                                      'authorizations': [{'current': bool(a.current),
                                          'device': getattr(a, 'device_model', '') or '',
                                          'app': getattr(a, 'app_name', '') or '',
                                          'created_at': a.date_created.isoformat() if getattr(a, 'date_created', None) else None}
                                          for a in auths]}, headers={'Cache-Control': 'no-store'})

    async def cleanup_client(self, item):
        try:
            await asyncio.wait_for(item['client'].disconnect(), 10)
        finally:
            item['client'].session.close()
            shutil.rmtree(item['directory'], ignore_errors=True)

    async def close_other_sessions_before_reissue(self, source, result):
        """Keep current panel sessions for this Telegram ID and revoke the others."""
        identity = str(source.me.id)
        preserved = set()
        source_authorizations = None
        for account in list(self.accounts().values()):
            me = getattr(account, 'me', None)
            known_id = str(me.id) if me else self.records.get(account.name, {}).get('telegram_id')
            if known_id != identity:
                continue
            if not (account.client.available() if callable(getattr(type(account.client), 'available', None))
                    else account.client.is_connected()):
                raise RuntimeError('PanelSessionUnavailable')
            for attempt in range(3):
                authorizations = (await self.call(account.client(
                    functions.account.GetAuthorizationsRequest()))).authorizations
                current = [auth.hash for auth in authorizations if auth.current]
                if len(current) == 1:
                    preserved.add(current[0])
                    if account is source:
                        source_authorizations = authorizations
                    break
                if attempt < 2:
                    await asyncio.sleep(1)
            else:
                raise RuntimeError('CurrentAuthorizationMissing')
        if source_authorizations is None:
            raise RuntimeError('CurrentAuthorizationMissing')
        to_close = [auth.hash for auth in source_authorizations
                    if not auth.current and auth.hash not in preserved]
        for authorization_hash in to_close:
            if not await self.call(source.client(
                    functions.account.ResetAuthorizationRequest(hash=authorization_hash))):
                raise RuntimeError('ResetNotConfirmed')
            result['other_sessions_closed'] += 1
        remaining = (await self.call(source.client(
            functions.account.GetAuthorizationsRequest()))).authorizations
        if not any(auth.current for auth in remaining) or any(
                not auth.current and auth.hash not in preserved for auth in remaining):
            raise RuntimeError('ResetNotConfirmed')
        result['other_sessions_checked'] = True

    async def replace(self, source, *, force=False, automatic_2fa=None, protect_new=False):
        if (self.owned(source) and not force) or source.me is None:
            return
        record = self.records.setdefault(source.name, {'received_at': time.time()})
        if source.name in self.pending:
            return
        if record.get('retry_at', 0) > time.time():
            return
        self.security.suspended.add(source.name)
        directory = Path(tempfile.mkdtemp(prefix='reissue-', dir=self.root/'temp'))
        item = {'directory': directory, 'source': source, 'expires': time.time()+600}
        if self.job and self.job.get('imported'):
            item['result'] = self.job['results'].get(source.name)
        if automatic_2fa is not None:
            item['automatic_2fa'] = automatic_2fa
        item['protect_new'] = protect_new
        try:
            self.import_stage(item.get('result'), 'Проверяю исходную сессию')
            proxy_url = getattr(source, 'proxy_url', None)
            client = self.factory(str(directory/'new'), 2040, 'b18441a1ff607e10a989891a5462e627', flood_sleep_threshold=0,
                                  **({'proxy': parse_proxy(proxy_url)} if proxy_url else {}),
                                  **getattr(source, 'device_options', {}))
            item['client'] = client
            me = source.me
            if not me or not me.phone:
                raise RuntimeError('PhoneUnavailable')
            # Only messages newer than this request and newer than the previous service message qualify.
            previous = await self.call(source.client.get_messages(777000, limit=1))
            last_id = previous[0].id if previous else 0
            requested_at = datetime.now(timezone.utc)
            self.import_stage(item.get('result'), 'Подключаю новую сессию')
            await self.call(client.connect())
            self.import_stage(item.get('result'), 'Запрашиваю код')
            sent = await self.call(client.send_code_request('+'+me.phone.lstrip('+')))
            self.import_stage(item.get('result'), 'Ожидаю код')
            record['status'] = 'Ожидание нового кода Telegram'
            if self.job and self.job.get('imported'):
                self.job['activity'] = f'Жду код для {source.name}.'
            self.save()
            code = None
            end = time.monotonic()+90
            while time.monotonic() < end:
                messages = await self.call(source.client.get_messages(777000, limit=5, min_id=last_id))
                for message in reversed(messages):
                    stamp = message.date
                    if stamp.tzinfo is None:
                        stamp = stamp.replace(tzinfo=timezone.utc)
                    text = message.message or ''
                    if message.id <= last_id or stamp < requested_at.replace(microsecond=0) or getattr(message, 'out', False):
                        continue
                    match = re.search(r'(?:Login code|Код (?:для входа|подтверждения))\s*:\s*(\d{4,8})\b', text, re.I)
                    if match:
                        code = match.group(1)
                        break
                if code:
                    break
                await asyncio.sleep(1)
            if not code:
                raise RuntimeError('CodeNotReceivedUseDeploy')
            self.import_stage(item.get('result'), 'Проверяю код')
            if self.job and self.job.get('imported'):
                self.job['activity'] = f'Проверяю вход для {source.name}.'
            try:
                await self.call(client.sign_in(phone=me.phone, code=code, phone_code_hash=sent.phone_code_hash))
            except errors.SessionPasswordNeededError:
                self.import_stage(item.get('result'), 'Проверяю пароль 2FA')
                password = self.security.passwords.get(str(me.id), {}).get('password')
                if password:
                    try:
                        await self.call(client.sign_in(password=password))
                    except errors.PasswordHashInvalidError:
                        password = None
                if not password:
                    self.pending[source.name] = item
                    record['status'] = 'Нужен текущий пароль 2FA'
                    self.import_stage(item.get('result'), 'Нужен текущий пароль 2FA')
                    self.save()
                    return
            await self.finish(item)
        finally:
            if source.name not in self.pending:
                self.security.suspended.discard(source.name)
            if source.name not in self.pending and 'client' in item:
                await self.cleanup_client(item)
            elif 'client' not in item:
                shutil.rmtree(directory, ignore_errors=True)

    async def finish(self, item):
        source, client = item['source'], item['client']
        self.import_stage(item.get('result'), 'Проверяю новую сессию')
        if self.accounts().get(source.name) is not source:
            raise RuntimeError('SourceAccountRemoved')
        me = await self.call(client.get_me())
        if not me or me.id != source.me.id or fingerprint(client) == fingerprint(source.client):
            raise RuntimeError('IndependentAuthorizationNotConfirmed')
        self.import_stage(item.get('result'), 'Сохраняю новую сессию')
        await self.call(client.disconnect())
        client.session.close()
        name = 'own_'+str(me.id)+'_'+uuid.uuid4().hex[:8]
        config = self.root/'Account'/(name+'.json')
        settings = {'app_id': 2040, 'app_hash': 'b18441a1ff607e10a989891a5462e627'}
        settings.update(getattr(source, 'import_metadata', {}))
        settings.update(getattr(source, 'device_options', {}))
        if proxy_url := getattr(source, 'proxy_url', None):
            settings['proxy'] = proxy_url
        if 'automatic_2fa' in item:
            settings['automatic_2fa'] = item['automatic_2fa']
        if language := session_language(source):
            settings['lang_code'] = language
        if system_language := session_system_language(source):
            settings['system_lang_code'] = system_language
        private_json(config, settings, exclusive=True)
        try:
            publish_session(item['directory']/'new.session', self.root/'Session'/(name+'.session'))
        except Exception:
            config.unlink(missing_ok=True)
            raise
        self.import_stage(item.get('result'), 'Подключаю новую сессию в панели')
        await self.connect_new()
        new = self.accounts().get(name)
        if not new or not new.me or new.me.id != me.id:
            self.records.setdefault(source.name, {})['status'] = 'Новая сессия сохранена, подключение не подтверждено; исходная сохранена'
            self.import_stage(item.get('result'), 'Сохранена, подключение не подтверждено')
            self.save()
            return
        self.mark_owned(new)
        if item.get('result') is not None:
            item['result']['new_session'] = True
        if item.get('protect_new'):
            self.import_stage(item.get('result'), 'Завершаю исходную сессию')
            try:
                if not await self.call(source.client.log_out()):
                    raise RuntimeError('LogoutNotConfirmed')
            except Exception as exc:
                if item.get('result') is not None:
                    item['result']['protection_error'] = type(exc).__name__
                self.records[new.name]['status'] = 'Новая сессия работает; завершение исходной сессии не подтверждено'
                self.save()
                raise
            if item.get('result') is not None:
                item['result']['protected'] = True
        self.import_stage(item.get('result'), 'Завершаю перевыпуск')
        await self.retire(source)
        self.import_stage(item.get('result'), 'Готово: новая сессия работает')
        self.records[new.name]['status'] = ('Новая сессия работает; исходная завершена' if item.get('protect_new')
                                            else 'Новая сессия работает; отзыв старых контролируется фоновой защитой')
        self.save()
        # Reset attempts use the new client only, obeying Telegram's fresh-session restriction.
        self.security.state.setdefault('accounts', {}).pop(new.name, None)
        self.security.save()

    async def run(self, name=None, *, force=False, names=None, imported_job=None, reissue=True, enable_2fa=None,
                  protect_new=False, close_others=False):
        self.job = imported_job if imported_job is not None else {
            'running': True, 'done': 0, 'errors': 0, 'account': name}
        try:
            if names is not None:
                sources = [self.accounts().get(account_name) for account_name in names]
            else:
                sources = list(self.accounts().values()) if name is None else [self.accounts().get(name)]
            for index, source in enumerate(sources):
                if imported_job is not None:
                    self.job['remaining'] = len(sources) - index - 1
                    self.job['current'] = names[index]
                if (source is None or self.accounts().get(source.name) is not source or not source.me
                        or (self.owned(source) and not force)):
                    if imported_job is not None:
                        self.job['errors'] += 1
                        result = self.job['results'][names[index]]
                        result['processed'] = True
                        self.import_stage(result, 'Пропущено: аккаунт недоступен')
                    continue
                try:
                    async with self.security.lock:
                        if imported_job is not None:
                            if enable_2fa:
                                self.job['activity'] = f'Проверяю и включаю 2FA для {source.name}.'
                                if reissue:
                                    self.import_stage(self.job['results'][source.name], 'Проверяю 2FA')
                                record = self.records.setdefault(source.name, {'received_at': time.time()})
                                try:
                                    await self.security.ensure_2fa(
                                        source, record, str(source.me.id),
                                        password_factory=lambda: ''.join(
                                            secrets.choice(string.ascii_lowercase + string.digits) for _ in range(16)))
                                except Exception as exc:
                                    self.job['errors'] += 1
                                    record['status'] = '2FA не подтверждена: ' + type(exc).__name__
                                self.save()
                                self.job['results'][source.name]['has_password'] = bool(
                                    self.security.passwords.get(str(source.me.id), {}).get('password'))
                            if reissue:
                                if close_others:
                                    self.job['activity'] = f'Проверяю другие сессии для {source.name}.'
                                    result = self.job['results'][source.name]
                                    self.import_stage(result, 'Проверяю другие сессии')
                                    try:
                                        await self.close_other_sessions_before_reissue(source, result)
                                    except Exception as exc:
                                        result['other_sessions_error'] = type(exc).__name__
                                        raise
                                self.job['activity'] = f'Запрашиваю код для {source.name}.'
                                await self.replace(source, force=True,
                                                   automatic_2fa=None if enable_2fa is None else False,
                                                   protect_new=protect_new)
                                if source.name in self.pending:
                                    self.job['needs_password'] += 1
                        elif force:
                            await self.replace(source, force=True)
                        else:
                            await self.replace(source)
                    self.job['done'] += 1
                except asyncio.CancelledError:
                    raise
                except errors.FloodWaitError as exc:
                    self.records.setdefault(source.name, {})['retry_at'] = time.time()+exc.seconds
                    self.records[source.name]['status'] = f'Ограничение Telegram: повтор не раньше чем через {exc.seconds} сек.'
                    self.job['errors'] += 1
                    if imported_job is not None and reissue:
                        self.import_stage(self.job['results'][source.name],
                                          f'Ограничение Telegram: подождать {exc.seconds} сек.')
                except Exception as exc:
                    self.records.setdefault(source.name, {})['status'] = 'Не перевыпущена: '+type(exc).__name__
                    self.job['errors'] += 1
                    if imported_job is not None and reissue:
                        self.import_stage(self.job['results'][source.name], 'Ошибка: '+type(exc).__name__)
                finally:
                    if imported_job is not None:
                        result = self.job['results'][names[index]]
                        result['processed'] = True
                        if result.get('_job_started') is not None:
                            result['total_elapsed'] = round(time.monotonic() - result['_job_started'], 1)
                self.save()
        finally:
            self.job['running'] = False
            if imported_job is not None:
                self.job['activity'] = ''
                self.job['current'] = None

    async def start(self, request, single=False):
        try:
            data = await request.json() if getattr(request, 'can_read_body', True) else {}
        except (ValueError, TypeError):
            return web.json_response({'error': 'Некорректный запрос'}, status=400)
        if not isinstance(data, dict):
            return web.json_response({'error': 'Некорректный запрос'}, status=400)
        if single and 'name' not in data:
            return web.json_response({'error': 'Укажите аккаунт'}, status=400)
        name = data.get('name')
        if 'name' in data and (not isinstance(name, str) or not name.strip()):
            return web.json_response({'error': 'Укажите аккаунт'}, status=400)
        force = single and data.get('confirmed_reissue') is True
        async with self.lock:
            if self.task and not self.task.done():
                return web.json_response({'error': 'Перевыпуск уже выполняется'}, status=409)
            if name is not None:
                source = self.accounts().get(name)
                if source is None:
                    return web.json_response({'error': 'Аккаунт не найден'}, status=404)
                if not source.me:
                    return web.json_response({'error': 'Аккаунт не подключён'}, status=409)
                if self.owned(source) and not force:
                    return web.json_response({'error': 'Сессия уже создана панелью'}, status=409)
                if name in self.pending:
                    return web.json_response({'error': 'Продолжите текущий вход, введя пароль 2FA'}, status=409)
            self.task = asyncio.create_task(self.run(name, force=force))
        return web.json_response({'started': True})

    async def start_one(self, request):
        return await self.start(request, single=True)

    async def start_imported(self, request):
        if not is_builtin_admin(request):
            return web.json_response({'error': 'Доступно только пользователю admin'}, status=403)
        try:
            data = await request.json()
        except (ValueError, TypeError):
            return web.json_response({'error': 'Некорректный запрос'}, status=400)
        names = data.get('names') if isinstance(data, dict) else None
        if not isinstance(names, list) or not names or any(
                not isinstance(name, str) or not name.strip() for name in names):
            return web.json_response({'error': 'Укажите импортированные аккаунты'}, status=400)
        reissue = data.get('reissue', True)
        enable_2fa = data.get('enable_2fa')
        protect_new = data.get('protect_new', False)
        close_others = data.get('close_others', False)
        if (type(reissue) is not bool or ('enable_2fa' in data and type(enable_2fa) is not bool)
                or type(protect_new) is not bool or type(close_others) is not bool
                or ((protect_new or close_others) and not reissue)):
            return web.json_response({'error': 'Некорректный выбор действий'}, status=400)
        async with self.lock:
            if self.task and not self.task.done():
                return web.json_response({'error': 'Перевыпуск уже выполняется'}, status=409)
            eligible, skipped = [], []
            results = {}
            for name in dict.fromkeys(names):
                account = self.accounts().get(name)
                me = getattr(account, 'me', None)
                record = self.records.get(name, {})
                identity = str(me.id) if me else record.get('telegram_id')
                results[name] = {'phone': getattr(me, 'phone', None) or record.get('phone') or '',
                                 'new_session': False, 'processed': False,
                                 'stage': 'В очереди', 'steps': [],
                                 'protected': False, 'protection_error': '',
                                 'other_sessions_checked': False, 'other_sessions_closed': 0,
                                 'other_sessions_error': '',
                                 'has_password': bool(self.security.passwords.get(identity, {}).get('password'))}
                if account is None or getattr(account, 'automatic_security', True) or not account.me or name in self.pending:
                    skipped.append(name)
                    results[name]['processed'] = True
                    if reissue:
                        self.import_stage(results[name], 'Пропущено: аккаунт недоступен')
                else:
                    eligible.append(name)
            imported_job = {'id': uuid.uuid4().hex, 'imported': True, 'running': bool(eligible),
                            'remaining': len(eligible), 'activity': '', 'done': 0, 'errors': 0,
                            'needs_password': 0, 'reissue': reissue, 'enable_2fa': enable_2fa,
                            'protect_new': protect_new, 'close_others': close_others,
                            'account': None, 'current': None, 'results': results}
            self.job = imported_job
            if eligible:
                self.task = asyncio.create_task(self.run(
                    force=True, names=eligible, imported_job=imported_job, reissue=reissue, enable_2fa=enable_2fa,
                    protect_new=protect_new, close_others=close_others))
        return web.json_response({'id': imported_job['id'], 'queued': len(eligible), 'skipped': skipped})

    async def imported_progress(self, request):
        if not is_builtin_admin(request):
            return web.json_response({'error': 'Доступно только пользователю admin'}, status=403)
        job = self.job if self.job and self.job.get('imported') else None
        if job:
            now = time.monotonic()
            for name, result in job['results'].items():
                if job['running'] and job['current'] == name and result.get('_stage_started') is not None:
                    result['stage_elapsed'] = round(now - result['_stage_started'], 1)
                    result['total_elapsed'] = round(now - result['_job_started'], 1)
                else:
                    result['stage_elapsed'] = None
        return web.json_response({'job': job}, headers={'Cache-Control': 'no-store'})

    async def password(self, request):
        data = await request.json()
        name = str(data.get('name', ''))
        async with self.lock, self.security.lock:
            item = self.pending.get(name)
            if not item or time.time() >= item['expires']:
                return web.json_response({'error': 'Запрос истёк или отсутствует'}, status=410)
            try:
                self.import_stage(item.get('result'), 'Проверяю введённый пароль 2FA')
                await self.call(item['client'].sign_in(password=str(data.get('password', ''))))
            except errors.PasswordHashInvalidError:
                self.import_stage(item.get('result'), 'Неверный пароль 2FA')
                return web.json_response({'error': 'Неверный пароль 2FA'}, status=400)
            await self.finish(item)
            self.pending.pop(name, None)
            self.security.suspended.discard(name)
            await self.cleanup_client(item)
        return web.json_response({'ok': True})

    async def cleanup(self):
        async with self.lock:
            for name, item in list(self.pending.items()):
                if item['expires'] <= time.time():
                    self.pending.pop(name)
                    self.security.suspended.discard(name)
                    await self.cleanup_client(item)

    async def close(self):
        await self.languages.close()
        for task in self.date_tasks.values():
            task.cancel()
        await asyncio.gather(*list(self.date_tasks.values()), return_exceptions=True)
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
        for item in self.pending.values():
            await self.cleanup_client(item)
        self.pending.clear()

    def register(self, app):
        app.router.add_get('/api/2fa', self.inventory)
        self.languages.register(app)
        app.router.add_post('/api/2fa/check', self.inspect)
        app.router.add_post('/api/2fa/reset-others', self.reset_other_sessions)
        app.router.add_post('/api/2fa/reissue', self.start)
        app.router.add_post('/api/2fa/reissue-one', self.start_one)
        app.router.add_post('/api/2fa/reissue-imported', self.start_imported)
        app.router.add_get('/api/2fa/reissue-imported', self.imported_progress)
        app.router.add_post('/api/2fa/password', self.password)
