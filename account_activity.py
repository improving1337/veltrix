"""Local per-session Telegram RPC counters and acknowledged account changes."""
import asyncio
import sqlite3
import time
from collections import Counter, defaultdict, deque
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from telethon import TelegramClient
from telethon.errors import MultiError, RPCError
from telethon.tl.functions.messages import GetMessagesViewsRequest

MOSCOW = ZoneInfo("Europe/Moscow")
ACTION_PREFIXES = (
    "Send", "Forward", "Edit", "Delete", "Join", "Leave", "ImportChatInvite",
    "UpdateProfile", "UpdateUsername", "UpdateBirthday", "UpdatePrivacy",
    "UpdateDialogFilter", "UploadProfilePhoto", "ReadHistory", "ReadMentions",
    "GetBotCallbackAnswer", "StartBot", "Vote", "SaveMusic", "UpdateStatus",
)
SESSION_ERRORS = {
    "AuthKeyUnregisteredError", "SessionRevokedError", "SessionExpiredError",
    "AuthKeyDuplicatedError", "AuthKeyInvalidError", "AuthKeyNotFound",
}
FREEZE_ERRORS = {"FrozenMethodInvalidError", "FrozenParticipantMissingError"}


class AccountActivity:
    def __init__(self, directory):
        path = Path(directory) / "security" / "account_activity.sqlite"
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS activity (
                account TEXT, day TEXT, metric TEXT, count INTEGER,
                PRIMARY KEY (account, day, metric)
            );
            CREATE TABLE IF NOT EXISTS freeze_accounts (
                identity TEXT PRIMARY KEY, source TEXT, added REAL, detected REAL, since REAL
            );
            CREATE TABLE IF NOT EXISTS hidden_freeze_sources (
                source TEXT PRIMARY KEY
            );
            CREATE TABLE IF NOT EXISTS report_sessions (
                session_key TEXT PRIMARY KEY, identity TEXT, name TEXT, lost REAL
            );
            CREATE TABLE IF NOT EXISTS recent_actions (
                identity TEXT, stamp REAL, label TEXT, PRIMARY KEY(identity, stamp)
            );
            CREATE TABLE IF NOT EXISTS issues (
                id INTEGER PRIMARY KEY AUTOINCREMENT, account TEXT, kind TEXT,
                active INTEGER DEFAULT 1, acknowledged INTEGER DEFAULT 0
            );
            CREATE UNIQUE INDEX IF NOT EXISTS current_issue ON issues(account, kind) WHERE active = 1;
        """)
        self.pending = Counter()
        self.actions = defaultdict(lambda: deque(maxlen=20))

    def observe(self, acc, *, session_lost=False):
        uid = getattr(acc.me, "id", None)
        metadata = acc.import_metadata
        session_key = f"session:{acc.name}:{metadata.get('added_at')}"
        previous = self.db.execute("SELECT identity FROM report_sessions WHERE session_key = ?",
                                   (session_key,)).fetchone()
        identity = f"id:{uid}" if uid else (previous[0] if previous else session_key)
        acc.client.activity_identity = identity
        source = str(metadata.get("import_source") or "").strip() or "None"
        added = metadata.get("added_at")
        freeze = acc.freeze or {}
        with self.db:
            self.db.execute("""
                INSERT OR IGNORE INTO freeze_accounts(identity, source, added) VALUES (?, ?, ?)
            """, (identity, source, added if isinstance(added, (int, float)) else None))
            if identity != session_key:
                # A failed first login may have left a row without a Telegram ID.
                self.db.execute("""
                    UPDATE freeze_accounts SET
                        detected = coalesce(detected, (SELECT detected FROM freeze_accounts WHERE identity = ?)),
                        since = coalesce(since, (SELECT since FROM freeze_accounts WHERE identity = ?))
                    WHERE identity = ? AND EXISTS (SELECT 1 FROM freeze_accounts WHERE identity = ?)
                """, (session_key, session_key, identity, session_key))
                self.db.execute("DELETE FROM freeze_accounts WHERE identity = ?", (session_key,))
            self.db.execute("""
                INSERT INTO report_sessions VALUES (?, ?, ?, ?)
                ON CONFLICT(session_key) DO UPDATE SET identity = excluded.identity,
                    lost = coalesce(report_sessions.lost, excluded.lost)
            """, (session_key, identity, acc.name, time.time() if session_lost else None))
            if freeze.get("frozen"):
                self._save_actions(identity)
                self.db.execute("""
                    UPDATE freeze_accounts SET detected = coalesce(detected, ?),
                        since = coalesce(since, ?) WHERE identity = ?
                """, (time.time(), freeze.get("since"), identity))

    def remember(self, identity, request):
        if not identity:
            return
        kind = type(request).__name__.removesuffix("Request")
        label = {
            "JoinChannel": "Подписка на канал", "LeaveChannel": "Выход из канала",
            "ImportChatInvite": "Вступление по приглашению", "SendMessage": "Отправка сообщения",
            "SendReaction": "Реакция", "GetMessagesViews": "Просмотр публикации",
            "ReadHistory": "Прочтение сообщений", "UpdateStatus": "Обновление статуса",
            "UpdateProfile": "Изменение профиля", "StartBot": "Запуск бота",
            "GetBotCallbackAnswer": "Нажатие кнопки бота",
        }.get(kind, kind)
        peer = getattr(request, "channel", None) or getattr(request, "peer", None)
        channel_id = getattr(peer, "channel_id", None)
        if channel_id:
            label += f" · канал {channel_id}"
        self.actions[identity].append((time.time(), label, identity))

    def _save_actions(self, identity):
        if identity not in self.actions:
            return
        self.db.executemany("""
            INSERT OR IGNORE INTO recent_actions
            SELECT identity, ?, ? FROM freeze_accounts WHERE identity = ? AND detected IS NULL
        """, self.actions[identity])
        self.db.execute("""
            DELETE FROM recent_actions WHERE identity = ? AND stamp < (
                SELECT stamp FROM recent_actions WHERE identity = ? ORDER BY stamp DESC LIMIT 1 OFFSET 19
            )
        """, (identity, identity))
        del self.actions[identity]

    def freeze_report(self):
        groups = {}
        hidden = {source for source, in self.db.execute(
            "SELECT source FROM hidden_freeze_sources")}
        for identity, source, added, detected, lost, name in self.db.execute("""
            SELECT f.identity, f.source, f.added, f.detected, min(s.lost), min(s.name)
            FROM freeze_accounts f LEFT JOIN report_sessions s ON s.identity = f.identity
            GROUP BY f.identity ORDER BY f.source, f.identity
        """):
            if source in hidden:
                continue
            group = groups.setdefault(source, dict(
                source=source, total=0, frozen=0, lost=0, first_added=None, members=[]))
            group["total"] += 1
            group["frozen"] += int(detected is not None)
            group["lost"] += int(lost is not None)
            if added is not None and (group["first_added"] is None or added < group["first_added"]):
                group["first_added"] = added
            group["members"].append(dict(identity=identity, name=name, frozen=detected, lost=lost))
        sources = sorted(groups.values(), key=lambda group: -group["frozen"])
        actions = Counter()
        for label, in self.db.execute("""
            SELECT (SELECT label FROM recent_actions a WHERE a.identity = f.identity
                    AND a.stamp < coalesce(f.since, f.detected) ORDER BY stamp DESC LIMIT 1)
            FROM freeze_accounts f WHERE detected IS NOT NULL
        """):
            actions[label or "Нет данных"] += 1
        return {"sources": sources, "hidden_sources": sorted(hidden), "actions": [
            {"label": label, "count": count} for label, count in actions.most_common()
        ]}

    def rename_source(self, old, new):
        if not isinstance(old, str) or not isinstance(new, str) or not new.strip() or len(new) > 160:
            raise ValueError("Укажите новое название источника до 160 символов")
        new = new.strip()
        if not self.db.execute("SELECT 1 FROM freeze_accounts WHERE source = ?", (old,)).fetchone():
            raise ValueError("Источник не найден")
        with self.db:
            self.db.execute("UPDATE freeze_accounts SET source = ? WHERE source = ?", (new, old))
        return new

    def set_source_hidden(self, source, hidden):
        if not isinstance(source, str) or type(hidden) is not bool:
            raise ValueError("Некорректный выбор источника")
        with self.db:
            if hidden:
                if not self.db.execute("SELECT 1 FROM freeze_accounts WHERE source = ?", (source,)).fetchone():
                    raise ValueError("Источник не найден")
                self.db.execute("INSERT OR IGNORE INTO hidden_freeze_sources(source) VALUES (?)", (source,))
            else:
                self.db.execute("DELETE FROM hidden_freeze_sources WHERE source = ?", (source,))

    def count(self, name, **counts):
        day = datetime.now(MOSCOW).date().isoformat()
        for metric, count in counts.items():
            if count:
                self.pending[name, day, metric] += count

    def flush(self):
        with self.db:
            for identity in list(self.actions):
                self._save_actions(identity)
            self.db.executemany("""
                INSERT INTO activity VALUES (?, ?, ?, ?)
                ON CONFLICT(account, day, metric) DO UPDATE SET count = count + excluded.count
            """, [(*key, value) for key, value in self.pending.items()])
        self.pending.clear()

    def report(self, name, days):
        end = datetime.now(MOSCOW).date()
        start = (end - timedelta(days=days - 1)).isoformat()
        metrics = Counter(dict(self.db.execute("""
            SELECT metric, SUM(count) FROM activity WHERE account = ? AND day >= ? GROUP BY metric
        """, (name, start))))
        for (account, day, metric), count in self.pending.items():
            if name == account and day >= start:
                metrics[metric] += count
        return {"counts": dict(metrics), "start": start, "end": end.isoformat()}

    def issue(self, name, kind):
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO issues(account, kind) VALUES (?, ?)", (name, kind))

    def resolve(self, name, kinds):
        with self.db:
            self.db.executemany("UPDATE issues SET active = 0 WHERE account = ? AND kind = ? AND active = 1",
                                [(name, kind) for kind in kinds])

    def notices(self):
        return [dict(id=row[0], account=row[1], kind=row[2]) for row in self.db.execute(
            "SELECT id, account, kind FROM issues WHERE acknowledged = 0 ORDER BY id")]

    def acknowledge(self, ids):
        with self.db:
            self.db.executemany("UPDATE issues SET acknowledged = 1 WHERE id = ?", [(value,) for value in ids])

    def prune(self):
        cutoff = (datetime.now(MOSCOW).date() - timedelta(days=90)).isoformat()
        with self.db:
            self.db.execute("DELETE FROM activity WHERE day < ?", (cutoff,))
            self.db.execute("DELETE FROM issues WHERE active = 0 AND acknowledged = 1")


class TrackedTelegramClient(TelegramClient):
    activity = None
    account_name = None
    activity_identity = None
    issue_handler = None
    demand_enabled = None
    demand_connect = None
    demand_idle_seconds = 5

    def available(self):
        return not getattr(self, '_terminal_error', None) and (bool(self.demand_enabled and self.demand_enabled()) or bool(self.is_connected()))

    def _schedule_idle_disconnect(self, delay=None):
        previous = getattr(self, '_demand_idle_task', None)
        if previous is not None:
            previous.cancel()
        if not (self.demand_enabled and self.demand_enabled()):
            return
        seconds = self.demand_idle_seconds if delay is None else delay

        async def idle():
            try:
                await asyncio.sleep(seconds)
                if (self.demand_enabled and self.demand_enabled()
                        and getattr(self, '_operation_owner', None) is None
                        and getattr(self, '_demand_calls', 0) == 0 and self.is_connected()):
                    self._demand_disconnecting = True
                    try:
                        await self.disconnect()
                    finally:
                        self._demand_disconnecting = False
            except asyncio.CancelledError:
                pass

        self._demand_idle_task = asyncio.create_task(idle())

    async def _call(self, sender, request, ordered=False, flood_sleep_threshold=None):
        if not (self.demand_enabled and self.demand_enabled()):
            return await self._tracked_call(sender, request, ordered, flood_sleep_threshold)
        # Connection validation calls get_me() through this same method. It must
        # neither acquire the lock again nor disconnect its caller's connection.
        task = asyncio.current_task()
        if (getattr(self, '_operation_owner', None) is task
                or getattr(self, '_validation_task', None) is task):
            return await self._tracked_call(sender, request, ordered, flood_sleep_threshold)
        if not hasattr(self, '_operation_lock'):
            self._operation_lock = asyncio.Lock()
        async with self._operation_lock:
            if (getattr(self, 'demand_available', None) and not self.demand_available()):
                raise ConnectionError('Аккаунт недоступен')
            if getattr(self, '_terminal_error', None):
                raise ConnectionError('Аккаунт недоступен: ' + self._terminal_error)
            self._operation_owner = task
            idle = getattr(self, '_demand_idle_task', None)
            if idle is not None:
                idle.cancel()
            from telethon.tl.functions.account import UpdateStatusRequest
            try:
                if not self.is_connected():
                    if not self.demand_connect or not await self.demand_connect():
                        raise ConnectionError('Не удалось подключить аккаунт Telegram')
                if getattr(self, 'demand_available', None) and not self.demand_available():
                    raise ConnectionError('Аккаунт недоступен')
                if getattr(self, '_terminal_error', None):
                    raise ConnectionError('Аккаунт недоступен: ' + self._terminal_error)
                # demand_connect may have replaced the sender while reconnecting.
                sender = getattr(self, '_sender', sender)
                await self._tracked_call(sender, UpdateStatusRequest(offline=False))
                return await self._tracked_call(sender, request, ordered, flood_sleep_threshold)
            finally:
                try:
                    if self.is_connected():
                        try:
                            await self._tracked_call(self._sender, UpdateStatusRequest(offline=True))
                        except Exception:
                            # A revoked session cannot send an offline update.
                            pass
                finally:
                    try:
                        if self.is_connected() and self.demand_enabled and self.demand_enabled():
                            await self.disconnect()
                    finally:
                        self._operation_owner = None

    async def _tracked_call(self, sender, request, ordered=False, flood_sleep_threshold=None):
        activity = self.activity
        if activity is None:
            try:
                return await super()._call(sender, request, ordered, flood_sleep_threshold)
            except (RPCError, OSError, TimeoutError) as exc:
                self.record_error(None, exc)
                raise
        batch = request if isinstance(request, (tuple, list)) else [request]
        actions = [type(item).__name__.startswith(ACTION_PREFIXES)
                   or isinstance(item, GetMessagesViewsRequest) and item.increment for item in batch]
        try:
            result = await super()._call(sender, request, ordered, flood_sleep_threshold)
        except MultiError as exc:
            for error, action, item in zip(exc.exceptions, actions, batch):
                if error:
                    self.record_error(activity, error)
                elif action:
                    activity.count(self.account_name, actions=1)
                    activity.remember(self.activity_identity, item)
            raise
        except (RPCError, OSError, TimeoutError) as exc:
            self.record_error(activity, exc)
            raise
        else:
            activity.count(self.account_name, actions=sum(actions))
            for item, action in zip(batch, actions):
                if action:
                    activity.remember(self.activity_identity, item)
            return result
        finally:
            activity.count(self.account_name, requests=len(batch))


    def record_error(self, activity, exc):
        error = type(exc).__name__
        limited = error.startswith(("Flood", "PeerFlood", "SlowMode", "Frozen", "ChatWriteForbidden",
                                    "UserBannedInChannel"))
        if activity is not None:
            activity.count(self.account_name, errors=1, restrictions=int(limited))
        if error in SESSION_ERRORS | FREEZE_ERRORS:
            self._terminal_error = error
        if self.issue_handler and error in SESSION_ERRORS | FREEZE_ERRORS:
            self.issue_handler(self.account_name, error)
