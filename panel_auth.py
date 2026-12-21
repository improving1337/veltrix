"""Telegram panel login. All state transitions run synchronously on one aiohttp loop."""

import asyncio
import hashlib
import hmac
import logging
import re
import secrets
import sqlite3
import time
from datetime import datetime
from html import escape
from pathlib import Path

from Cryptodome.Hash import SHA256
from Cryptodome.PublicKey import ECC
from Cryptodome.Signature import DSS

import aiohttp
from aiohttp import web

import panel_users

AUTH = web.AppKey("telegram_auth")
DEVICE = "X-Veltrix-Key"
SESSION = "X-Veltrix-Session"
LIFE = 90 * 86400
PUBLIC = {"/api/auth/" + action for action in ("start", "poll", "verify", "cancel")}
LABELS = dict(
    approved="Вход разрешён",
    denied="Заявка отклонена",
    expired="Время истекло",
    consumed="Вход выполнен",
    cancelled="Заявка отменена",
)
LOG = logging.getLogger(__name__)


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def stamp(ts):
    return datetime.fromtimestamp(ts).strftime("%H:%M · %d.%m.%Y")


def browser(ua):
    os = next(
        (
            name
            for key, name in [
                ("Android", "Android"),
                ("iPhone", "iOS"),
                ("iPad", "iPadOS"),
                ("Windows", "Windows"),
                ("Macintosh", "macOS"),
                ("Linux", "Linux"),
            ]
            if key in ua
        ),
        "Неизвестная ОС",
    )
    app = next(
        (
            name
            for key, name in [
                ("Edg", "Edge"),
                ("OPR", "Opera"),
                ("Firefox", "Firefox"),
                ("FxiOS", "Firefox"),
                ("Chrome", "Chrome"),
                ("CriOS", "Chrome"),
                ("Safari", "Safari"),
            ]
            if key in ua
        ),
        "Браузер",
    )
    return f"{os} · {app}"


def reply(**data):
    return web.json_response(data, headers={"Cache-Control": "no-store"})


def button(text, data):
    return {"text": text, "callback_data": data}


class Login:
    def __init__(self, root, users, env, *, activity=None, status=None, updater=None):
        self.updater = updater
        self.activity = activity
        self.status = status
        self.autopilot_status = None
        self.users = users
        self.token = env("PANEL_BOT_TOKEN") or env("TELEGRAM_BOT_TOKEN") or env("BOT_TOKEN")
        self.owners = set(filter(None, re.split(r"[,\s]+", env("PANEL_ADMIN_IDS"))))
        if not all(re.fullmatch("[1-9][0-9]{0,15}", uid) for uid in self.owners):
            raise ValueError("Проверьте PANEL_ADMIN_IDS")
        self.bot = ""
        self.geo = None
        if path := env("PANEL_GEOIP_DB"):
            import maxminddb

            self.geo = maxminddb.open_database(path)
        path = Path(root) / "security"
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        file = path / "panel-login.sqlite"
        file.touch(mode=0o600, exist_ok=True)
        self.db = sqlite3.connect(file, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.sql = self.db.execute
        self.db.executescript("""
        PRAGMA journal_mode=WAL;
        PRAGMA secure_delete=ON;
        CREATE TABLE IF NOT EXISTS signed_requests(nonce TEXT PRIMARY KEY, expires INTEGER);
        CREATE TABLE IF NOT EXISTS update_receipt(uid TEXT PRIMARY KEY, message INTEGER, target TEXT);
        CREATE TABLE IF NOT EXISTS config(k TEXT PRIMARY KEY, v INTEGER);
        CREATE TABLE IF NOT EXISTS requests(id TEXT PRIMARY KEY, name TEXT, rev TEXT, device TEXT,
          ip TEXT, agent TEXT, location TEXT, created INTEGER, state TEXT, actor TEXT, failures INTEGER DEFAULT 0);
        CREATE INDEX IF NOT EXISTS recent ON requests(created);
        CREATE TABLE IF NOT EXISTS codes(id TEXT, uid TEXT, hash TEXT, msg INTEGER, edited TEXT,
          PRIMARY KEY(id,uid));
        CREATE TABLE IF NOT EXISTS sessions(id TEXT PRIMARY KEY, token TEXT UNIQUE, started INTEGER, seen INTEGER);
        CREATE TABLE IF NOT EXISTS blocks(id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT, value TEXT, until INTEGER, UNIQUE(kind,value));
        CREATE TABLE IF NOT EXISTS history(at INTEGER, event TEXT);
        """)
        for key, default in [("requests", 6), ("errors", 5), ("minutes", 10), ("paused", 0)]:
            self.sql(
                "INSERT OR IGNORE INTO config VALUES(?,?)",
                (key, max(1, int(env("PANEL_LOGIN_" + key.upper()) or default)) if default else 0),
            )
        # Legacy cookie sessions cannot prove possession of a signing key.
        if not self.one("SELECT 1 FROM config WHERE k='signed_login'"):
            with self.db:
                self.sql("DELETE FROM sessions")
                self.sql("INSERT INTO config VALUES('signed_login',1)")
        self.tasks = set()

    def one(self, query, *args):
        return self.sql(query, args).fetchone()

    def config(self):
        return dict(self.sql("SELECT * FROM config"))

    def record(self, rid):
        return self.one("SELECT * FROM requests WHERE id=?", rid)

    def recipients(self, name):
        if name == panel_users.OWNER:
            return None, self.owners
        user = self.users.records.get(name, {})
        uid = user.get("telegram_id")
        return user.get("revision"), {uid} if uid else set()

    def valid(self, row, uid):
        rev, ids = self.recipients(row["name"])
        return row["rev"] == rev and uid in ids

    def audit(self, event):
        self.sql("INSERT INTO history VALUES(?,?)", (int(time.time()), event))

    def spawn(self, coroutine):
        task = asyncio.create_task(coroutine)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    def locate(self, ip):
        if self.geo:
            try:
                entry = self.geo.get(ip) or {}
                names = [entry.get(k, {}).get("names", {}) for k in ("city", "country")]
                place = ", ".join(n.get("ru") or n["en"] for n in names if n.get("ru") or n.get("en"))
                if place:
                    return place
            except ValueError:
                pass
        return "Локация неизвестна"

    def blocked(self, ip, device):
        return self.one(
            "SELECT 1 FROM blocks WHERE until>? AND (value=? OR value=?)", time.time(), ip, device
        )

    def block(self, kind, value, until):
        self.sql(
            """INSERT INTO blocks(kind,value,until) VALUES(?,?,?) ON CONFLICT(kind,value)
                     DO UPDATE SET until=max(until,excluded.until)""",
            (kind, value, until),
        )
        field = "ip" if kind == "IP" else "device"
        for row in self.sql(
            f"SELECT * FROM requests WHERE {field}=? AND state IN ('pending','approved')", (value,)
        ).fetchall():
            self.change(row, "denied")
        self.sql(f"DELETE FROM sessions WHERE id IN (SELECT id FROM requests WHERE {field}=?)", (value,))

    def change(self, row, state, actor=None):
        self.sql("UPDATE requests SET state=?,actor=? WHERE id=?", (state, actor, row["id"]))
        self.sql("UPDATE codes SET hash=NULL WHERE id=?", (row["id"],))
        self.audit(f"{row['name']} · {row['ip']} · {row['device'][:8]} · {LABELS[state]} {actor or ''}")

    def check(self, row):
        if row["state"] in ("pending", "approved"):
            if time.time() >= row["created"] + 300:
                self.change(row, "expired")
            elif self.config()["paused"] or self.blocked(row["ip"], row["device"]):
                self.change(row, "denied")
        return self.record(row["id"])

    async def verify(self, request):
        """Require a fresh P-256 signature over the exact request, including uploaded bytes."""
        headers = request.headers
        public = headers.get(DEVICE, "")
        token = headers.get(SESSION, "")
        nonce = headers.get("X-Veltrix-Nonce", "")
        signature = headers.get("X-Veltrix-Signature", "")
        if not (re.fullmatch(r"04[0-9a-f]{128}", public)
                and re.fullmatch(r"[0-9a-f]{128}", signature)
                and re.fullmatch(r"[0-9]{10}-[0-9a-f]{32}", nonce)
                and re.fullmatch(r"[A-Za-z0-9_-]{0,64}", token)):
            return False
        issued = int(nonce[:10])
        if abs(time.time() - issued) > 120:
            raise web.HTTPForbidden(text="Проверьте дату и время на устройстве.")
        if request.path in PUBLIC and (request.content_length or 0) > 1024:
            raise web.HTTPRequestEntityTooLarge(max_size=1024, actual_size=request.content_length)
        body = await request.read()
        if request.content_type.startswith("multipart/"):
            # aiohttp's multipart parser reads the stream, not the cached request body.
            request.content.unread_data(body)
        fields = ("veltrix-v1", public, token, nonce, request.method, request.raw_path,
                  headers.get("Content-Type", ""), hashlib.sha256(body).hexdigest())
        try:
            key = ECC.import_key(bytes.fromhex(public), curve_name="P-256")
            DSS.new(key, "fips-186-3").verify(SHA256.new("\n".join(fields).encode()), bytes.fromhex(signature))
        except (ValueError, TypeError):
            return False
        if abs(time.time() - issued) > 120:
            return False
        # Persist the replay guard across panel restarts.
        inserted = self.sql("INSERT OR IGNORE INTO signed_requests VALUES(?, ?)", (nonce, issued + 121))
        return inserted.rowcount == 1

    def session(self, request):
        row = self.one(
            """SELECT r.*,s.started,s.seen FROM sessions s JOIN requests r USING(id)
            WHERE token=? AND device=? AND started>?""",
            digest(request.headers.get(SESSION, "")),
            digest(request.headers.get(DEVICE, "")),
            time.time() - LIFE,
        )
        if not row or not self.valid(row, row["actor"]):
            return None
        if time.time() - row["seen"] > 15:
            self.sql("UPDATE sessions SET seen=? WHERE id=?", (int(time.time()), row["id"]))
        return row

    def active(self, name):
        return [
            r
            for r in self.sql(
                """SELECT r.*,s.started,s.seen FROM sessions s JOIN requests r USING(id)
                  WHERE name=? AND started>? ORDER BY seen DESC""",
                (name, time.time() - LIFE),
            )
            if self.valid(r, r["actor"])
        ]

    async def devices(self, request):
        data = await request.json() if request.method == "POST" and request.path == "/api/devices" else {}
        if not isinstance(data, dict):
            raise web.HTTPBadRequest()
        current = self.session(request)
        if not current:
            raise web.HTTPUnauthorized()
        response = reply(ok=True)
        for row in self.active(current["name"]):
            if (
                request.path == "/api/logout"
                and row["id"] == current["id"]
                or request.path != "/api/logout"
                and (data.get("id") == row["id"] or data.get("id") == "others" and row["id"] != current["id"])
            ):
                self.sql("DELETE FROM sessions WHERE id=?", (row["id"],))
                if row["id"] == current["id"]:
                    response = reply(ok=True, signed_out=True)
        if request.method == "POST":
            return response
        return reply(
            items=[
                dict(
                    current=r["id"] == current["id"],
                    **{k: r[k] for k in ("id", "ip", "agent", "location", "actor", "started", "seen")},
                )
                for r in self.active(current["name"])
            ]
        )

    async def start(self, request, name):
        if not self.bot or not self.token or not self.owners:
            return reply(error="Бот входа пока недоступен. Обратитесь к администратору.")
        rev, ids = self.recipients(name)
        now = int(time.time())
        key = request.headers[DEVICE]
        device, ip = digest(key), request.remote or "?"
        cfg = self.config()
        if cfg["paused"] or self.blocked(ip, device):
            return reply(error="Новые входы временно запрещены.")
        count = self.one(
            "SELECT count(*) FROM requests WHERE created>? AND (ip=? OR device=?)", now - 3600, ip, device
        )[0]
        if count + 1 >= cfg["requests"]:
            for kind, value in [("IP", ip), ("Браузер", device)]:
                self.block(kind, value, now + 3600)
            self.audit(f"{ip} · лимит заявок")
            response = reply(error="Лимит заявок исчерпан. Повторите через час.")
            return response
        for row in self.sql(
            "SELECT * FROM requests WHERE device=? AND state IN ('pending','approved')", (device,)
        ).fetchall():
            self.change(row, "cancelled")
        rid = secrets.token_hex(12)
        self.sql(
            """INSERT INTO requests(id,name,rev,device,ip,agent,location,created,state)
                 VALUES(?,?,?,?,?,?,?,?,'pending')""",
            (
                rid,
                name,
                rev,
                device,
                ip,
                browser(request.headers.get("User-Agent", "")),
                self.locate(ip),
                now,
            ),
        )
        self.audit(f"{name} · {ip} · {device[:8]} · запрос")
        row = self.record(rid)
        codes = set()
        for uid in ids:
            code = f"{secrets.randbelow(100000):05d}"
            while code in codes:
                code = f"{secrets.randbelow(100000):05d}"
            codes.add(code)
            self.sql(
                "INSERT INTO codes(id,uid,hash) VALUES(?,?,?)", (rid, uid, self.code_hash(rid, uid, code))
            )
            self.spawn(self.deliver(row, uid, code))
        response = reply(id=rid, left=300, link=f"https://t.me/{self.bot}?start={rid}", device=device[:8])
        return response

    def code_hash(self, rid, uid, code):
        return hmac.digest(self.token.encode(), f"panel:{rid}:{uid}:{code}".encode(), "sha256").hex()

    async def public(self, request):
        if (
            request.headers.get("X-Panel") != "1"
            or request.content_length is None
            or request.content_length > 1024
        ):
            raise web.HTTPForbidden()
        try:
            body = await request.json()
        except ValueError:
            raise web.HTTPBadRequest()
        if not isinstance(body, dict):
            raise web.HTTPBadRequest()
        action = request.path.rsplit("/", 1)[1]
        if action == "start":
            name = str(body.get("username", panel_users.OWNER)).lower().strip()
            if not re.fullmatch("[a-z0-9_.-]{3,32}", name):
                return reply(error="Проверьте имя пользователя.")
            return await self.start(request, name)
        row = self.record(str(body.get("id")))
        if not row or row["device"] != digest(request.headers[DEVICE]):
            return reply(state="cancelled", error="Заявка недоступна в этом браузере.")
        row = self.check(row)
        rid = row["id"]
        if row["state"] not in ("pending", "approved"):
            return reply(state=row["state"])
        if action == "cancel":
            self.change(row, "cancelled")
            return reply(state="cancelled")
        actor = row["actor"]
        if action == "verify" and row["state"] == "pending":
            code = str(body.get("code", ""))
            for c in self.sql("SELECT uid,hash FROM codes WHERE id=?", (rid,)):
                if hmac.compare_digest(self.code_hash(rid, c["uid"], code), c["hash"]):
                    actor = c["uid"]
            if not actor:
                self.sql("UPDATE requests SET failures=failures+1 WHERE id=?", (rid,))
                cfg = self.config()
                self.audit(f"{row['ip']} · неверный код")
                if row["failures"] + 1 >= cfg["errors"]:
                    for kind, value in [("IP", row["ip"]), ("Браузер", row["device"])]:
                        self.block(kind, value, int(time.time()) + 60 * cfg["minutes"])
                    return reply(state="denied")
                return reply(state="pending", error="Неверный код. Попробуйте ещё раз.")
        if not actor:
            delivered = self.one("SELECT 1 FROM codes WHERE id=? AND msg IS NOT NULL", rid)
            return reply(
                state="pending",
                delivered=bool(delivered),
                left=max(0, row["created"] + 300 - int(time.time())),
            )
        if not self.valid(row, actor):
            self.change(row, "cancelled")
            return reply(state="cancelled")
        token = secrets.token_urlsafe(32)
        now = int(time.time())
        self.sql("BEGIN IMMEDIATE")
        try:
            self.change(row, "consumed", actor)
            self.sql("DELETE FROM sessions WHERE token=?", (digest(request.headers.get(SESSION, "")),))
            self.sql("INSERT INTO sessions VALUES(?,?,?,?)", (rid, digest(token), now, now))
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise
        response = reply(state="consumed", ok=True, session=token)
        for uid in self.recipients(row["name"])[1]:
            self.spawn(self.notice(row, uid, now))
        return response

    async def api(self, method, **payload):
        # Bot API requires the token in its HTTPS endpoint. Never log the URL or body.
        try:
            async with self.http.post(
                f"https://api.telegram.org/bot{self.token}/{method}", json=payload, allow_redirects=False
            ) as response:
                return (await response.json()).get("result")
        except (aiohttp.ClientError, TimeoutError, ValueError):
            return None

    def notify_publication(self, channel, message_id):
        if not self.token:
            return
        link = channel.removeprefix("https://")
        for uid in self.owners:
            self.spawn(self.api("sendMessage", chat_id=uid,
                                text=f"Новый пост для автопилота: {link}/{message_id}",
                                link_preview_options={"is_disabled": True}))

    async def send(self, uid, text, rows):
        markup = {"inline_keyboard": rows}
        return await self.api("sendMessage", chat_id=uid, text=text, parse_mode="HTML", reply_markup=markup)

    @staticmethod
    def details(r):
        return (
            f"👤 {escape(r['name'])}\n💻 {r['agent']} · <code>{r['device'][:8]}</code>\n"
            f"📍 {escape(r['location'])} · {r['ip']}"
        )

    async def deliver(self, row, uid, code):
        rid = row["id"]
        msg = await self.send(
            uid,
            f"🔐 <b>Заявка на вход</b>\n\nТолько для панели Veltrix.\n"
            f"🔑 Код входа — <code>{code}</code>\n{self.details(row)}\n"
            f"⏳ Срок действия — 5 минут с момента заявки (до {stamp(row['created']+300)}). "
            "Если вы не запрашивали вход, отклоните заявку.",
            [
                [button("🟢 Разрешить", "allow:" + rid), button("🔴 Отклонить", "deny:" + rid)],
                [button("🚫 Заблокировать устройство", "block:" + rid)],
            ],
        )
        if msg:
            current = self.one("SELECT hash FROM codes WHERE id=? AND uid=?", rid, uid)
            if current and current["hash"] and current["hash"] != self.code_hash(rid, uid, code):
                await self.api(
                    "editMessageText",
                    chat_id=uid,
                    message_id=msg["message_id"],
                    text="🔐 Заявка обновлена",
                    reply_markup={"inline_keyboard": []},
                )
            else:
                self.sql("UPDATE codes SET msg=? WHERE id=? AND uid=?", (msg["message_id"], rid, uid))
        else:
            self.audit(f"{row['name']} · ошибка доставки")

    async def notice(self, row, uid, now):
        await self.send(
            uid,
            f"🟢 <b>Выполнен вход в панель</b>\n{self.details(row)}\n🕓 {stamp(now)}\n"
            "Если это были вы, проигнорируйте сообщение. Иначе отзовите доступ.",
            [
                [button("🔴 Это не я — завершить сеанс", "end:" + row["id"])],
                [button("🔒 Управление устройствами", "devices:" + row["id"])],
            ],
        )

    async def maintenance(self):
        cleanup = 0
        while True:
            now = int(time.time())
            for row in self.sql(
                "SELECT * FROM requests WHERE state IN ('pending','approved') AND created<=?", (now - 300,)
            ).fetchall():
                self.check(row)
            edits = self.sql(
                """SELECT c.*,r.state FROM codes c JOIN requests r USING(id)
                       WHERE msg IS NOT NULL AND state!='pending' AND edited IS NOT state LIMIT 30"""
            ).fetchall()
            for item in edits:
                state = item["state"]
                ok = await self.api(
                    "editMessageText",
                    chat_id=item["uid"],
                    message_id=item["msg"],
                    text="🔐 Veltrix · " + LABELS[state],
                    reply_markup={"inline_keyboard": []},
                )
                self.sql(
                    "UPDATE codes SET edited=? WHERE id=? AND uid=?",
                    (state if ok or item["edited"] == "retry" else "retry", item["id"], item["uid"]),
                )
            if now >= cleanup:
                cleanup = now + 60
                self.sql("DELETE FROM signed_requests WHERE expires<=?", (now,))
                self.sql("DELETE FROM blocks WHERE until<=?", (now,))
                self.sql("DELETE FROM sessions WHERE started<=?", (now - LIFE,))
                self.sql("DELETE FROM history WHERE at<?", (now - 30 * 86400,))
                self.sql("DELETE FROM requests WHERE created<?", (now - LIFE - 301,))
                self.sql("DELETE FROM codes WHERE id NOT IN (SELECT id FROM requests)")
            await asyncio.sleep(2)

    async def menu(self, uid, action, arg):
        if uid not in self.owners:
            return "Нет прав"
        cfg = self.config()
        title = "🔒 <b>Защита входа в панель</b>"
        rows = []
        if action in ("pause", "resume"):
            self.sql("UPDATE config SET v=? WHERE k='paused'", (int(action == "pause"),))
            if action == "pause":
                for r in self.sql("SELECT * FROM requests WHERE state IN ('pending','approved')").fetchall():
                    self.change(r, "cancelled")
        if action == "limit" and arg in ("requests", "errors", "minutes"):
            values = {"requests": [3, 6, 10, 20], "errors": [1, 3, 5, 10], "minutes": [1, 5, 10, 30]}[arg]
            self.sql(
                "UPDATE config SET v=? WHERE k=?", (next((v for v in values if v > cfg[arg]), values[0]), arg)
            )
        if action == "unblock" and arg.isdigit():
            self.sql("DELETE FROM blocks WHERE rowid=?", (arg,))
            action = "blocks"
        if action == "blocks":
            for b in self.sql(
                "SELECT id AS rowid,* FROM blocks WHERE until>? ORDER BY until LIMIT 40", (time.time(),)
            ):
                rows.append([button(f"Снять · {b['kind']} {b['value'][:39]}", f"unblock:{b['rowid']}")])
            if not rows:
                title += "\nБлокировок нет"
        elif action == "history":
            for r in self.sql("SELECT rowid,* FROM history ORDER BY rowid DESC LIMIT 15"):
                title += f"\n{stamp(r['at'])} · {escape(r['event'])}"
        elif action == "recent":
            for r in self.sql("SELECT * FROM requests ORDER BY rowid DESC LIMIT 12"):
                title += f"\n{escape(r['name'])} · {r['agent']} · {r['device'][:8]} · {r['ip']}"
                rows.append(
                    [
                        button("🚫 " + r["device"][:8], "block:" + r["id"]),
                        button("🚫 " + r["ip"], "ip:" + r["id"]),
                    ]
                )
        else:
            cfg = self.config()
            title += "\nНажмите на лимит, чтобы изменить его."
            rows = [
                [
                    (
                        button("Возобновить вход", "resume")
                        if cfg["paused"]
                        else button("Приостановить вход", "pause")
                    )
                ],
                [button("Блокировки", "blocks"), button("Заблокировать", "recent")],
                [button("История попыток", "history")],
                [button(f"Блокировать с заявки №{cfg['requests']} за час", "limit:requests")],
                [button(f"Ошибок на заявку: {cfg['errors']}", "limit:errors")],
                [button(f"Блокировка за ошибки: {cfg['minutes']} мин", "limit:minutes")],
            ]
        if action in ("blocks", "history", "recent"):
            rows.append([button("Назад", "menu")])
        await self.send(uid, title, rows)
        return "Готово"

    async def edit(self, uid, message_id, text, rows):
        return await self.api("editMessageText", chat_id=uid, message_id=message_id, text=text,
                              parse_mode="HTML", reply_markup={"inline_keyboard": rows})

    async def update_panel(self, uid):
        if uid not in self.owners or not self.updater:
            return
        message = await self.send(uid, "📦 Проверяю GitHub · main. Если есть обновление, панель перезапустится.", [])
        if not message:
            return
        mid = message["message_id"]
        try:
            result = await self.updater.update_from_bot()
            if result.get("restarting"):
                # The updater schedules shutdown immediately. Save the receipt before any further await.
                self.sql("INSERT OR REPLACE INTO update_receipt VALUES(?,?,?)", (uid, mid, result["target"]))
                return
            if result.get("busy"):
                text = "⏳ Обновление уже выполняется."
            elif result.get("error"):
                text = "⚠️ Не удалось подготовить обновление. Проверьте репозиторий и доступ к GitHub в настройках."
            else:
                text = f"✅ Уже установлена актуальная версия · <code>{result['target'][:7]}</code>"
        except Exception:
            text = "⚠️ Ошибка проверки обновления. Проверьте настройки панели."
        await self.edit(uid, mid, text, [])

    async def report_update(self):
        for uid, mid, target in self.sql("SELECT * FROM update_receipt").fetchall():
            if uid in self.owners:
                for _ in range(50):
                    state = self.updater.snapshot()
                    if state.get("phase") != "restart":
                        break
                    await asyncio.sleep(1)
                ok = state.get("phase") == "success" and state.get("current") == target
                text = (f"✅ Панель обновлена · <code>{target[:7]}</code>" if ok else
                        "⚠️ Установка не подтверждена. Проверьте версию в настройках панели.")
                if not await self.edit(uid, mid, text, []):
                    continue
            self.sql("DELETE FROM update_receipt WHERE uid=? AND target=?", (uid, target))

    async def handle(self, uid, data, message_id=None):
        if data == "autopilot" or data.startswith("autopilot:"):
            if uid not in self.owners or not self.autopilot_status:
                return "Нет доступа"
            page = data.partition(":")[2] or "0"
            if not re.fullmatch(r"[0-9]{1,9}", page):
                return "Неизвестная страница"
            text, page, pages = self.autopilot_status(int(page))
            controls = []
            if page:
                controls.append(button("⬅️", f"autopilot:{page - 1}"))
            controls.append(button("🔄 Обновить", f"autopilot:{page}"))
            if page + 1 < pages:
                controls.append(button("➡️", f"autopilot:{page + 1}"))
            payload = dict(chat_id=uid, text=text, parse_mode="HTML",
                           link_preview_options={"is_disabled": True},
                           reply_markup={"inline_keyboard": [controls]})
            if message_id and data != "autopilot":
                await self.api("editMessageText", message_id=message_id, **payload)
            else:
                await self.api("sendMessage", **payload)
            return "Готово"
        if data in ("status", "show_status"):
            if uid not in self.owners or not self.status:
                return "Нет доступа"
            rows = [[button("🔄 Обновить", "status")]]
            if self.autopilot_status:
                rows.append([button("🤖 Статус автопилота", "autopilot")])
            if message_id and data == "status":
                await self.edit(uid, message_id, self.status(), rows)
            else:
                await self.send(uid, self.status(), rows)
            return "Готово"
        action, _, rid = data.partition(":")
        if action not in ("allow", "deny", "block", "ip", "end", "devices", "open"):
            return await self.menu(uid, action, rid)
        row = self.record(rid)
        if not row or not (self.valid(row, uid) or uid in self.owners and action in ("block", "ip")):
            return "Нет доступа"
        row = self.check(row)
        if action == "end":
            self.sql("DELETE FROM sessions WHERE id=?", (rid,))
            return "Сеанс завершён"
        if action == "devices":
            rows = [
                [button(f"Завершить · {r['agent']} · {r['ip']}", "end:" + r["id"])]
                for r in self.active(row["name"])[:40]
            ]
            await self.send(uid, "🔒 Активные устройства · " + row["name"], rows)
            return "Готово"
        if action in ("block", "ip"):
            if uid not in self.owners and (action == "ip" or row["state"] != "pending"):
                return "Нет доступа"
            kind, value = ("IP", row["ip"]) if action == "ip" else ("Браузер", row["device"])
            self.block(kind, value, 253402300799)
            return "Заблокировано"
        if row["state"] != "pending" or not self.one("SELECT 1 FROM codes WHERE id=? AND uid=?", rid, uid):
            return "Заявка закрыта"
        if action == "open":
            existing = self.one("SELECT msg FROM codes WHERE id=? AND uid=?", rid, uid)["msg"]
            if existing:
                await self.api(
                    "sendMessage",
                    chat_id=uid,
                    text="🔐 Сверьте устройство " + row["device"][:8] + " и подтвердите вход в заявке выше.",
                    reply_parameters={"message_id": existing},
                )
                return "Заявка открыта"
            # A user may be starting the bot for the first time. Rotate only their own code.
            code = f"{secrets.randbelow(100000):05d}"
            other = list(self.sql("SELECT uid,hash FROM codes WHERE id=? AND uid!=?", (rid, uid)))
            while any(self.code_hash(rid, c["uid"], code) == c["hash"] for c in other):
                code = f"{secrets.randbelow(100000):05d}"
            self.sql(
                "UPDATE codes SET hash=?, msg=NULL WHERE id=? AND uid=?",
                (self.code_hash(rid, uid, code), rid, uid),
            )
            self.spawn(self.deliver(row, uid, code))
            return "Заявка открыта"
        self.change(row, "approved" if action == "allow" else "denied", uid)
        return "Вход разрешён" if action == "allow" else "Вход отклонён"

    async def send_account_alerts(self, uid):
        if uid not in self.owners or not self.activity:
            return
        rows = self.activity.pending_alerts(uid)
        if not rows:
            return
        from account_activity import MOSCOW
        icons = {"frozen": "🧊", "session": "🔴", "proxy": "🌐", "removed": "🗑"}
        lines = ["⚠️ <b>Veltrix · Изменения в аккаунтах</b>"]
        for _, name, kind, reason, created, active in rows:
            when = datetime.fromtimestamp(created, MOSCOW)
            closed = " · событие закрыто" if not active and kind != "removed" else ""
            lines.append(f"{icons.get(kind, '⚠️')} <b>{escape(reason)}</b>\n"
                         f"Аккаунт · <code>{escape(name[:180])}</code>\n"
                         f"🕓 {when:%H:%M · %d.%m.%Y} МСК{closed}")
        result = await self.send(uid, "\n\n".join(lines), [[button("📊 Статус аккаунтов", "show_status")]])
        self.activity.delivered(uid, rows, bool(result))

    async def account_notifications(self, uid):
        while True:
            try:
                await self.send_account_alerts(uid)
            except Exception:
                LOG.warning("Не удалось обработать очередь уведомлений об аккаунтах")
                await asyncio.sleep(30)
            await asyncio.sleep(3)

    async def listen(self):
        offset = 0
        while not self.bot:
            info = await self.api("getMe")
            if info:
                self.bot = info["username"]
            else:
                await asyncio.sleep(5)
        await self.api(
            "setMyCommands", commands=[
                dict(command="autopilot", description="🤖 Статус автопилота"),
                dict(command="status", description="📊 Статус аккаунтов"),
                dict(command="update", description="📦 Обновить панель из GitHub"),
                dict(command="security", description="🔒 Защита входа в панель"),
            ]
        )
        while True:
            updates = await self.api(
                "getUpdates", offset=offset, timeout=20, allowed_updates=["message", "callback_query"]
            )
            if updates is None:
                await asyncio.sleep(4)
            for update in updates or []:
                offset = update["update_id"] + 1
                cb = update.get("callback_query", {})
                msg = cb.get("message") or update.get("message", {})
                sender = (cb or msg).get("from", {})
                uid = str(sender.get("id"))
                if msg.get("chat", {}).get("type") != "private" or msg["chat"]["id"] != sender.get("id"):
                    continue
                try:
                    if cb:
                        result = await self.handle(uid, cb.get("data", ""), msg.get("message_id"))
                        await self.api("answerCallbackQuery", callback_query_id=cb["id"], text=result)
                    elif msg.get("text", "").strip() in ("/update", "/update@" + self.bot):
                        if uid in self.owners:
                            self.spawn(self.update_panel(uid))
                        else:
                            await self.send(uid, "Команда доступна владельцу панели.", [])
                    elif (command := msg.get("text", "").split("@", 1)[0].strip()) in ("/status", "/autopilot"):
                        if uid in self.owners:
                            await self.handle(uid, command[1:])
                        else:
                            await self.send(uid, "Команда доступна владельцу панели.", [])
                    elif msg.get("text", "").startswith("/start "):
                        await self.handle(uid, "open:" + msg["text"][7:])
                    elif msg.get("text") in ("/start", "/security"):
                        if uid in self.owners:
                            await self.menu(uid, "menu", "")
                        else:
                            await self.send(uid, "Veltrix · Ваш Telegram ID: " + uid, [])
                except Exception:
                    LOG.warning("Не удалось обработать команду бота входа")

    async def lifecycle(self, app):
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as self.http:
            if self.token and self.owners:
                if self.updater:
                    self.spawn(self.report_update())
                self.spawn(self.listen())
                if self.activity:
                    for uid in self.owners:
                        self.spawn(self.account_notifications(uid))
            else:
                LOG.warning("Вход отключён. Настройте PANEL_BOT_TOKEN и PANEL_ADMIN_IDS")
            self.spawn(self.maintenance())
            yield
            for task in self.tasks:
                task.cancel()
            await asyncio.gather(*self.tasks, return_exceptions=True)
            self.db.close()
            if self.geo:
                self.geo.close()

    def register(self, app):
        app[AUTH] = self
        app.cleanup_ctx.append(self.lifecycle)
        for path in PUBLIC:
            app.router.add_post(path, self.public)
        app.router.add_get("/api/devices", self.devices)
        app.router.add_post("/api/devices", self.devices)
        app.router.add_post("/api/logout", self.devices)
