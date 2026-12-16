"""Phone/code/password login and individual .session imports for the panel."""
import asyncio
import json
import os
import re
import secrets
import shutil
import sqlite3
import tempfile
import time
import zipfile
import zlib
from pathlib import Path

from aiohttp import web
from telethon import TelegramClient, errors

from account_proxy import parse_proxy, probe_proxy
from account_security import private_json
from panel_users import is_builtin_admin

MAX_SESSION_BYTES = 15 * 1024 * 1024
MAX_ARCHIVE_SESSION_BYTES = 100 * 1024 * 1024
SESSION_FILENAME = re.compile(r"[A-Za-z0-9_+\-]{1,100}\.session")


MAX_DEVICE_JSON_BYTES = 16 * 1024
DEVICE_FIELDS = {"device_model": ("device_model", "device"),
                 "system_version": ("system_version", "sdk"),
                 "app_version": ("app_version",)}


def device_options(config):
    if not isinstance(config, dict):
        return {}
    options = {}
    for key, aliases in DEVICE_FIELDS.items():
        for alias in aliases:
            value = config.get(alias)
            if isinstance(value, str) and value.strip() and len(value) <= 128:
                options[key] = value.strip()
                break
    return options


def parse_device_json(content):
    try:
        return device_options(json.loads(content.decode("utf-8-sig")))
    except (ValueError, RecursionError):
        return {}


def extract_session_archive(path, directory):
    with zipfile.ZipFile(path) as archive:
        sessions = [entry for entry in archive.infolist()
                    if not entry.is_dir() and entry.filename.endswith(".session")]
        if not sessions:
            raise ValueError("В ZIP нет файлов .session.")
        if sum(entry.file_size for entry in sessions if entry.file_size <= MAX_SESSION_BYTES) > MAX_ARCHIVE_SESSION_BYTES:
            raise OverflowError()

        companions = {entry.filename.replace("\\", "/"): entry for entry in archive.infolist()
                      if not entry.is_dir() and entry.filename.endswith(".json")
                      and entry.file_size <= MAX_DEVICE_JSON_BYTES}
        extracted = []
        for index, entry in enumerate(sessions):
            filename = entry.filename.replace("\\", "/").rsplit("/", 1)[-1]
            source = directory / f"entry-{index}"
            problem = None
            if not SESSION_FILENAME.fullmatch(filename):
                problem = ("Недопустимое имя файла .session в ZIP.", 400)
            elif entry.file_size > MAX_SESSION_BYTES:
                problem = ("Файл .session внутри ZIP больше 15 МБ.", 413)
            else:
                try:
                    with archive.open(entry) as stream, source.open("xb") as destination:
                        shutil.copyfileobj(stream, destination)
                except (zipfile.BadZipFile, RuntimeError, EOFError, zlib.error, NotImplementedError):
                    problem = ("Не удалось прочитать файл .session внутри ZIP.", 400)
            device = {}
            companion = companions.get(entry.filename.replace("\\", "/").removesuffix(".session") + ".json")
            if problem is None and companion:
                try:
                    with archive.open(companion) as stream:
                        device = parse_device_json(stream.read(MAX_DEVICE_JSON_BYTES))
                except (zipfile.BadZipFile, RuntimeError, EOFError, zlib.error, NotImplementedError):
                    pass
            extracted.append((filename, source, problem, device))
        return extracted


def fail(message, status=400):
    return web.json_response({"error": message}, status=status)


def publish_session(source, destination):
    """Publish a complete 0600 file atomically without replacing an existing session."""
    fd, temporary = tempfile.mkstemp(dir=destination.parent, prefix=".session-")
    try:
        with os.fdopen(fd, "wb") as out, source.open("rb") as src:
            shutil.copyfileobj(src, out)
            out.flush()
            os.fsync(out.fileno())
        os.link(temporary, destination)
    finally:
        Path(temporary).unlink(missing_ok=True)


class AccountDeploy:
    def __init__(self, directory, accounts, connect_new, client_factory=TelegramClient,
                 clock=time.time, proxy_check=probe_proxy):
        self.directory = Path(directory)
        self.accounts = accounts
        self.connect_new = connect_new
        self.client_factory = client_factory
        self.clock = clock
        self.proxy_check = proxy_check
        self.on_created = None
        self.pending = {}
        self.lock = asyncio.Lock()
        self.upload_connections = {}
        self.upload_connection_task = None

    async def request(self, operation):
        return await asyncio.wait_for(operation, 45)

    async def discard(self, token):
        item = self.pending.pop(token, None)
        if item:
            try:
                await asyncio.wait_for(item["client"].disconnect(), 10)
            finally:
                item["client"].session.close()
                shutil.rmtree(item["directory"], ignore_errors=True)

    async def cleanup(self):
        async with self.lock:
            for token, item in list(self.pending.items()):
                if item["expires"] <= self.clock():
                    try:
                        await self.discard(token)
                    except Exception:
                        pass

    async def shutdown(self):
        if self.upload_connection_task and not self.upload_connection_task.done():
            self.upload_connection_task.cancel()
            await asyncio.gather(self.upload_connection_task, return_exceptions=True)
        for token in list(self.pending):
            try:
                await self.discard(token)
            except Exception:
                pass

    async def send_code(self, request):
        data = await request.json()
        try:
            proxy_url = str(data.get("proxy") or "").strip()
            proxy = parse_proxy(proxy_url)
        except ValueError as exc:
            return fail(str(exc))
        phone = re.sub(r"[\s()]", "", str(data.get("phone", "")))
        if re.fullmatch(r"[1-9][0-9]{6,14}", phone):
            phone = "+" + phone
        if not re.fullmatch(r"\+[1-9][0-9]{6,14}", phone):
            return fail("Введите номер в международном формате: +79991234567")
        if not await self.proxy_check(proxy_url):
            return fail("Прокси не подключается к Telegram. Укажите рабочий прокси.", 503)
        async with self.lock:
            if len(self.pending) >= 20:
                return fail("Слишком много незавершённых входов. Отмените их или подождите 10 минут.", 429)
            if any(item["phone"] == phone for item in self.pending.values()):
                return fail("Для этого номера уже запрошен код. Завершите или отмените вход.", 409)
            if any(str(getattr(a.me, "phone", "")).lstrip("+") == phone[1:] for a in self.accounts().values()):
                return fail("Этот номер уже добавлен в панель.", 409)
            temporary = Path(tempfile.mkdtemp(prefix="login-", dir=self.directory / "temp"))
            token = secrets.token_urlsafe(32)
            try:
                client = self.client_factory(str(temporary / "account"), 2040, "b18441a1ff607e10a989891a5462e627",
                                             flood_sleep_threshold=0, proxy=proxy)
            except Exception as exc:
                shutil.rmtree(temporary, ignore_errors=True)
                return self.error(exc)
            self.pending[token] = {"client": client, "directory": temporary, "phone": phone,
                                   "expires": self.clock() + 600, "stage": "code",
                                   "proxy": proxy_url,
                                   "import_source": str(data.get("source") or "").strip()[:160]}
            try:
                await self.request(client.connect())
                sent = await self.request(client.send_code_request(phone))
                self.pending[token]["hash"] = sent.phone_code_hash
            except Exception as exc:
                await self.discard(token)
                return self.error(exc)
            return web.json_response({"token": token, "stage": "code", "expires_in": 600})

    def error(self, exc):
        if isinstance(exc, errors.FloodWaitError):
            return fail(f"Telegram просит подождать {exc.seconds} секунд.", 429)
        messages = {
            "PhoneCodeInvalidError": "Неверный код. Попробуйте ещё раз.",
            "PhoneCodeExpiredError": "Код истёк. Отмените вход и запросите новый.",
            "PasswordHashInvalidError": "Неверный пароль 2FA.",
            "PhoneNumberInvalidError": "Неверный номер телефона.",
            "PhoneNumberBannedError": "Номер заблокирован Telegram.",
            "AuthRestartError": "Telegram требует повторить вход. Запросите новый код.",
            "TimeoutError": "Telegram не ответил вовремя. Попробуйте ещё раз.",
        }
        return fail(messages.get(type(exc).__name__, f"Ошибка Telegram: {type(exc).__name__}"))

    async def verify(self, request):
        data = await request.json()
        token = str(data.get("token", ""))
        async with self.lock:
            item = self.pending.get(token)
            if not item:
                return fail("Вход не найден. Запросите код снова.", 404)
            if self.clock() >= item["expires"]:
                await self.discard(token)
                return fail("Время входа истекло. Запросите код снова.", 410)
            client = item["client"]
            try:
                if item["stage"] == "password":
                    password = data.get("password")
                    if not isinstance(password, str) or not password:
                        return fail("Введите текущий пароль 2FA.")
                    await self.request(client.sign_in(password=password))
                elif item["stage"] == "code":
                    code = str(data.get("code", "")).replace(" ", "").strip()
                    if not re.fullmatch(r"\d{4,8}", code):
                        return fail("Введите код из Telegram.")
                    await self.request(client.sign_in(phone=item["phone"], code=code, phone_code_hash=item["hash"]))
                return await self.finish(token)
            except errors.SessionPasswordNeededError:
                item["stage"] = "password"
                return web.json_response({"stage": "password"})
            except Exception as exc:
                return self.error(exc)

    async def finish(self, token):
        item = self.pending[token]
        client = item["client"]
        me = item.get("me") or await self.request(client.get_me())
        if me is None:
            return fail("Telegram не подтвердил авторизацию.")
        if any(getattr(a.me, "id", None) == me.id for a in self.accounts().values()):
            await self.discard(token)
            return fail("Этот Telegram-аккаунт уже добавлен в панель.", 409)
        name = "phone_" + str(me.id)
        session = self.directory / "Session" / (name + ".session")
        config = self.directory / "Account" / (name + ".json")
        if session.exists() or config.exists():
            await self.discard(token)
            return fail("Файлы этого аккаунта уже существуют. Они не были перезаписаны.", 409)
        # Mark as authorized so a failed disk operation can be retried without using the code again.
        item["stage"] = "authorized"
        item["me"] = me
        await self.request(client.disconnect())
        client.session.close()
        private_json(config, {"app_id": 2040, "app_hash": "b18441a1ff607e10a989891a5462e627", "phone": item["phone"],
                              "import_source": item["import_source"], "proxy": item["proxy"],
                              "added_at": time.time()}, exclusive=True)
        try:
            publish_session(item["directory"] / "account.session", session)
        except Exception:
            config.unlink(missing_ok=True)
            raise
        self.pending.pop(token)
        shutil.rmtree(item["directory"], ignore_errors=True)
        added, connected = await self.connect_new()
        if self.on_created:
            self.on_created(name)
        return web.json_response({"stage": "done", "account": name, "added": added, "connected": connected})

    async def cancel(self, request):
        data = await request.json()
        async with self.lock:
            await self.discard(str(data.get("token", "")))
        return web.json_response({"ok": True})

    async def upload(self, request):
        async with self.lock:
            if self.upload_connection_task and not self.upload_connection_task.done():
                return fail("Предыдущий импорт ещё подключает аккаунты.", 409)
            reader = await request.multipart()
            part = await reader.next()
            if part is None or not part.filename:
                return fail("Выберите файл .session или .zip.")
            filename = part.filename
            zipped = filename.lower().endswith(".zip")
            manual_security = request.query.get("manual_security") == "1" and is_builtin_admin(request)
            if zipped and not is_builtin_admin(request):
                return fail("Импорт ZIP доступен только пользователю admin.", 403)
            if not zipped and not SESSION_FILENAME.fullmatch(filename):
                return fail("Имя файла: латинские буквы, цифры, +, - и _, расширение .session.")
            parallel = request.query.get("parallel")
            if parallel is not None and parallel not in ("2", "3", "4", "5"):
                return fail("Выберите от 2 до 5 одновременных подключений.")
            temporary = Path(tempfile.mkdtemp(prefix="session-", dir=self.directory / "temp"))
            source = temporary / "upload"
            try:
                total = 0
                with source.open("xb") as stream:
                    while chunk := await part.read_chunk():
                        total += len(chunk)
                        if total > MAX_SESSION_BYTES:
                            return fail("Файл больше 15 МБ.", 413)
                        stream.write(chunk)
                device = {}
                proxy_url = None
                companion = await reader.next()
                while companion is not None:
                    if companion.name == "proxy" and proxy_url is None:
                        proxy_url = (await companion.text()).strip()
                    elif companion.name == "device" and not zipped:
                        if companion.filename != Path(filename).with_suffix(".json").name:
                            return fail("Имя JSON должно совпадать с именем файла .session.")
                        content = bytearray()
                        while chunk := await companion.read_chunk():
                            content.extend(chunk)
                            if len(content) > MAX_DEVICE_JSON_BYTES:
                                return fail("Файл JSON больше 16 КБ.", 413)
                        device = parse_device_json(content)
                    else:
                        return fail("Некорректные поля импорта.")
                    companion = await reader.next()
                try:
                    parse_proxy(proxy_url)
                except ValueError as exc:
                    return fail(str(exc))
                if not await self.proxy_check(proxy_url):
                    return fail("Прокси не подключается к Telegram. Укажите рабочий прокси.", 503)
                if zipped:
                    try:
                        entries = await asyncio.to_thread(extract_session_archive, source, temporary)
                    except OverflowError:
                        return fail("Общий размер файлов .session внутри ZIP больше 100 МБ.", 413)
                    except ValueError as exc:
                        return fail(str(exc))
                    except (zipfile.BadZipFile, RuntimeError, OSError, EOFError, zlib.error):
                        return fail("Не удалось прочитать ZIP. Проверьте формат и отсутствие пароля.")
                else:
                    entries = [(filename, source, None, device)]

                items = []
                accounts = []
                for entry_name, entry_source, problem, device in entries:
                    if problem is None:
                        problem = self.save_uploaded_session(
                            entry_source, entry_name, manual_security=zipped or manual_security,
                            import_source=request.query.get("source", "").strip()[:160], device=device,
                            proxy=proxy_url)
                    if problem:
                        message, status = problem
                        if len(entries) == 1:
                            return fail(message, status)
                        items.append({"filename": entry_name, "error": message})
                    else:
                        name = Path(entry_name).stem
                        accounts.append(name)
                        items.append({"filename": entry_name, "account": name})

                result = {"added": 0, "connected": 0}
                if len(accounts) == 1:
                    result["account"] = accounts[0]
                if zipped:
                    result["items"] = items
                if accounts:
                    options = {"max_parallel": int(parallel)} if parallel is not None else {}
                    if request.query.get("background_connect") == "1" and is_builtin_admin(request):
                        token = secrets.token_urlsafe(24)
                        connection = {"running": True, "total": len(accounts), "checked": 0,
                                      "connected": 0, "started": time.monotonic()}
                        if len(self.upload_connections) >= 16:
                            self.upload_connections.pop(next(iter(self.upload_connections)))
                        self.upload_connections[token] = connection
                        self.upload_connection_task = asyncio.create_task(
                            self.connect_upload(connection, set(accounts), options))
                        result.update(added=len(accounts), connection_id=token)
                    else:
                        result["added"], result["connected"] = await self.connect_new(**options)
                return web.json_response(result)
            finally:
                shutil.rmtree(temporary, ignore_errors=True)

    async def connect_upload(self, connection, accounts, options):
        def attempted(name, connected):
            if name in accounts:
                connection["checked"] += 1
                connection["connected"] += int(connected)

        try:
            await self.connect_new(on_attempt=attempted, **options)
        except Exception:
            connection["error"] = "Аккаунты сохранены, но проверка подключения прервалась."
        finally:
            connection["running"] = False

    async def upload_progress(self, request):
        if not is_builtin_admin(request):
            return fail("Доступно только пользователю admin.", 403)
        connection = self.upload_connections.get(request.match_info["token"])
        if connection is None:
            return fail("Нет данных о подключении. Проверьте сохранённые аккаунты в «Профилях».", 404)
        return web.json_response({
            **{key: value for key, value in connection.items() if key != "started"},
            "elapsed": time.monotonic() - connection["started"],
        }, headers={"Cache-Control": "no-store"})

    def save_uploaded_session(self, source, filename, *, manual_security, import_source="", device=None, proxy=None):
        name = Path(filename).stem
        session = self.directory / "Session" / filename
        config = self.directory / "Account" / (name + ".json")
        if session.exists() or config.exists() or name in self.accounts():
            return "Аккаунт или файл с таким именем уже существует.", 409
        try:
            with sqlite3.connect(source.as_uri() + "?mode=ro", uri=True) as db:
                if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                    raise ValueError()
                row = db.execute("SELECT auth_key FROM sessions").fetchone()
                if not row or not row[0]:
                    raise ValueError()
        except (sqlite3.Error, ValueError):
            return "Это не авторизованный файл сессии Telethon (SQLite).", 400
        settings = {"app_id": 2040, "app_hash": "b18441a1ff607e10a989891a5462e627"}
        settings.update(import_source=import_source, added_at=time.time(), proxy=proxy, **(device or {}))
        if manual_security:
            settings["automatic_security"] = False
        private_json(config, settings, exclusive=True)
        try:
            publish_session(source, session)
        except Exception:
            config.unlink(missing_ok=True)
            raise
        return None

    def register(self, app):
        app.router.add_post("/api/deploy/phone", self.send_code)
        app.router.add_post("/api/deploy/verify", self.verify)
        app.router.add_post("/api/deploy/cancel", self.cancel)
        app.router.add_post("/api/deploy/session", self.upload)
        app.router.add_get("/api/deploy/session/progress/{token}", self.upload_progress)
