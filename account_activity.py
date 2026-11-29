"""Local per-session Telegram RPC counters and acknowledged account changes."""
import sqlite3
from collections import Counter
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
            CREATE TABLE IF NOT EXISTS issues (
                id INTEGER PRIMARY KEY AUTOINCREMENT, account TEXT, kind TEXT,
                active INTEGER DEFAULT 1, acknowledged INTEGER DEFAULT 0
            );
            CREATE UNIQUE INDEX IF NOT EXISTS current_issue ON issues(account, kind) WHERE active = 1;
        """)
        self.pending = Counter()

    def count(self, name, **counts):
        day = datetime.now(MOSCOW).date().isoformat()
        for metric, count in counts.items():
            if count:
                self.pending[name, day, metric] += count

    def flush(self):
        with self.db:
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
    issue_handler = None

    async def _call(self, sender, request, ordered=False, flood_sleep_threshold=None):
        activity = self.activity
        if activity is None:
            return await super()._call(sender, request, ordered, flood_sleep_threshold)
        batch = request if isinstance(request, (tuple, list)) else [request]
        actions = [type(item).__name__.startswith(ACTION_PREFIXES)
                   or isinstance(item, GetMessagesViewsRequest) and item.increment for item in batch]
        try:
            result = await super()._call(sender, request, ordered, flood_sleep_threshold)
        except MultiError as exc:
            for error, action in zip(exc.exceptions, actions):
                if error:
                    self.record_error(activity, error)
                elif action:
                    activity.count(self.account_name, actions=1)
            raise
        except (RPCError, OSError, TimeoutError) as exc:
            self.record_error(activity, exc)
            raise
        else:
            activity.count(self.account_name, actions=sum(actions))
            return result
        finally:
            activity.count(self.account_name, requests=len(batch))


    def record_error(self, activity, exc):
        error = type(exc).__name__
        limited = error.startswith(("Flood", "PeerFlood", "SlowMode", "Frozen", "ChatWriteForbidden",
                                    "UserBannedInChannel"))
        activity.count(self.account_name, errors=1, restrictions=int(limited))
        if self.issue_handler and error in SESSION_ERRORS | FREEZE_ERRORS:
            self.issue_handler(self.account_name, error)
