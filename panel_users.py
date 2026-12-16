"""Panel operators and deny-by-default authorization for the HTTP API."""
import asyncio
import hashlib
import hmac
import re
import secrets
from pathlib import Path

from aiohttp import web

from account_security import private_json, read_json

STORE = web.AppKey("panel_users")
IDENTITY = "panel_identity"
OWNER = "admin"


def is_builtin_admin(request):
    return request.get(IDENTITY) == (OWNER, None)


SERVICES = {
    "channels": "Подписки", "views": "Просмотры", "reactions": "Реакции", "reposts": "Репосты",
    "polls": "Опросы", "multi": "Уч", "subentry": "Саб+Уч", "starts": "Запуск бота",
    "btn": "Нажатие кнопки", "unsub": "Отписки",
}
GROUPS = {
    "overview": ("Overview", {"view": "Просмотр дэшборда"}),
    "accounts": ("Профили", {"view": "Просмотр профилей и экспорт", "edit": "Редактирование профилей и меток",
                             "delete": "Удаление аккаунтов и сессий", "leave": "Массовый выход из каналов и папок",
                             "sessions": "Просмотр списка сессий", "security": "Управление сессиями, 2FA и языком"}),
    "upload": ("Deploy", {"phone": "Вход по номеру", "import": "Импорт сессий и архивов",
                          "settings": "Настройки подключения новых аккаунтов"}),
    "messages": ("Inbox", {"view": "Чтение переписок", "load": "Загрузка диалогов",
                           "send": "Отправка сообщений и вложений", "manage": "Пометки о прочтении, блокировки и очистка",
                           "buttons": "Нажатие кнопок и открытие приложений в чате"}),
    "orders": ("Услуги", {f"{service}.{suffix}": f"{label} · {action}" for service, label in SERVICES.items()
                          for suffix, action in (("view", "просмотр"), ("create", "создание"), ("manage", "остановка и ускорение"))}),
    "automatic": ("Автопилот", {"view": "Просмотр выбранных каналов", "settings": "Настройки расписания, участников и реакций",
                               "control": "Запуск и остановка мониторинга", "add": "Добавление каналов", "remove": "Удаление каналов",
                               "test": "Тест поста", "launch": "Запуск участия из теста",
                               "agents": "Управление агентами комментариев (все каналы)"}),
    "cs3bet": ("CS3BET", {"view": "Просмотр счетов, балансов и матчей", "bet": "Ставки и редактирование шаблона",
                          "bulk": "Создание и управление вилками", "promo": "Ввод промокодов",
                          "miniapp": "Открытие Mini App выбранного аккаунта", "rewards": "Получение наград"}),
    "scenarios": ("Сценарии", {"view": "Просмотр сценариев и журналов", "manage": "Сохранение шаблонов и групп",
                               "run": "Предпросмотр, запуск и управление сценариями со всеми поддерживаемыми действиями"}),
    "vpn": ("VPN и Mini App", {"issue": "Получение VPN и отправка ссылки на почту", "history": "История выданных ссылок VPN",
                              "settings": "Настройки VPN и редактирование записей", "miniapp": "Открытие Mini App по ссылке",
                              "transfer": "Передача и удаление локальной сессии Veltrix"}),
    "settings": ("Настройки", {"view": "Просмотр настроек панели", "edit": "Изменение настроек панели",
                                "gmail": "Настройки Gmail"}),
}
PERMISSIONS = {f"{tab}.{code}" for tab, (_, features) in GROUPS.items() for code in features}


def access(request):
    return request.get("panel_access", Access(owner=True)) if hasattr(request, "get") else Access(owner=True)


class Access:
    def __init__(self, record=None, *, owner=False):
        self.owner = owner
        record = record or {}
        self.tabs = frozenset(record.get("tabs", ()))
        self.permissions = frozenset(record.get("permissions", ()))
        self.channels = record.get("channels", [])
        self.all_channels = self.channels is None

    def can(self, right):
        return self.owner or (right.split(".", 1)[0] in self.tabs and right in self.permissions)

    def channel(self, channel_id):
        return self.owner or self.all_channels or channel_id in self.channels

    def can_any(self, *rights):
        return any(self.can(right) for right in rights)

    def order(self, job):
        extra = job.get("extra") or {}
        if self.owner or not extra.get("giveaway_deadline"):
            return True
        from automatic_multi import channel_key
        channel = job.get("link", "").rsplit("/", 1)[0]
        return self.can("automatic.view") and self.channel(channel_key(channel))

    def account_list(self):
        return self.can("accounts.view") or any(self.can(right) for right in PERMISSIONS if
            right.startswith(("cs3bet.", "messages.", "scenarios.")) or right in ("vpn.miniapp", "vpn.transfer"))


def allowed(request, user):
    path = request.path
    read = request.method in ("GET", "HEAD")
    if path in ("/", "/api/me", "/api/logout") and (read or path == "/api/logout"):
        return True
    if path in ("/api/inbox", "/api/events", "/sound.mp3"):
        return read and user.can("messages.view")
    if path == "/api/overview":
        return read and user.can_any("overview.view", "cs3bet.view")
    if path == "/api/panel-settings":
        return user.can_any("settings.view", "settings.edit", "upload.settings") if read else user.can_any("settings.edit", "upload.settings")
    if path.startswith("/api/update"):
        return False
    if path.startswith("/api/deploy/") or path.startswith("/api/upload/"):
        return user.can("upload.phone" if path.rsplit("/", 1)[-1] in {"phone", "verify", "cancel"} else "upload.import")
    if path == "/api/proxy/check":
        return request.method == "POST" and user.can_any("upload.phone", "upload.import", "accounts.edit")
    if path == "/api/proxy/replace-failed":
        return request.method == "POST" and user.can("accounts.edit")
    if path == "/api/security":
        return user.can("upload.settings")
    if path == "/api/freeze-report":
        return read and user.can("accounts.view")
    if path.startswith("/api/freeze-report/source/"):
        return request.method == "POST" and user.can("accounts.edit")
    if path == "/api/accounts":
        return read and user.account_list()
    if path == "/api/account-notices/ack":
        return user.can("accounts.edit")
    if path in ("/api/accounts/delete-unauthorized", "/api/accounts/delete-frozen"):
        return user.can("accounts.delete")
    if path.startswith("/api/transfer/"):
        return user.can("vpn.transfer")
    if path.startswith("/api/accounts/"):
        parts = path.strip("/").split("/")
        tail = parts[3:]
        if not tail:
            return request.method == "DELETE" and user.can("accounts.delete")
        if tail[0] == "chats":
            if request.match_info.get("chat_id", "").lstrip("0") == "777000":
                return False
            action = tail[2] if len(tail) > 2 else ""
            return user.can({
                "messages": "messages.view", "avatar": "messages.view", "media": "messages.view",
                "send": "messages.send", "read": "messages.manage", "block": "messages.manage",
                "click": "messages.buttons", "webview": "messages.buttons",
            }.get(action, ""))
        if tail[0] == "resolve":
            return user.can("messages.send")
        if tail[0] == "miniapp":
            return user.can("vpn.miniapp")
        if tail[0] == "avatar" and read:
            return user.account_list()
        if tail[0] == "leave":
            return user.can("accounts.leave")
        if tail[0] == "language":
            return user.can_any("accounts.edit", "accounts.security")
        if read and tail[0] in {"full", "activity", "music", "profile-photos"}:
            return user.can("accounts.view")
        return user.can("accounts.edit") if tail[0] in {
            "apply-template", "profile-copy", "flag", "avatar", "music", "profile-photos",
            "profile", "proxy", "spam-status", "open", "open-bio", "last-seen",
        } else False
    if path.startswith("/api/template/"):
        return user.can("accounts.edit")
    if path == "/api/2fa" or path.startswith("/api/2fa/"):
        if path == "/api/2fa" and read:
            return user.can_any("accounts.sessions", "accounts.security")
        return user.can("accounts.security")
    if path.startswith("/api/inbox/"):
        return user.can("messages.load" if path.endswith("/load-dialogs") else "messages.manage")
    if path.startswith("/api/cs3bet"):
        verb = path.split("/")[3] if len(path.split("/")) > 3 else ""
        if verb in {"matches", "template"} and read:
            return user.can_any("cs3bet.view", "cs3bet.bet", "cs3bet.bulk")
        if verb == "rewards" and read:
            return user.can_any("cs3bet.view", "cs3bet.rewards")
        if verb == "bulk":
            return user.can("cs3bet.bulk")
        if verb == "promo":
            return user.can("cs3bet.promo")
        if verb == "open":
            return user.can("cs3bet.miniapp")
        if verb == "bet" or verb == "template" and not read:
            return user.can("cs3bet.bet")
        if verb == "rewards" and not read:
            return user.can("cs3bet.rewards")
        return read and user.can("cs3bet.view")
    if path == "/api/automatic":
        return read and user.can("automatic.view")
    if path == "/api/automatic/agents" or path.startswith("/api/automatic/agents/"):
        return user.all_channels and user.can("automatic.agents")
    if path == "/api/automatic/channels":
        return request.method == "POST" and user.can("automatic.add")
    if path in ("/api/automatic/start-all", "/api/automatic/stop-all"):
        return user.all_channels and user.can("automatic.control")
    if path.startswith("/api/automatic/channels/"):
        ident = request.match_info.get("id")
        if ident is None or not user.channel(ident):
            return False
        action = path.split("/", 5)[5] if path.count("/") >= 5 else ""
        feature = {"": "remove", "start": "control", "stop": "control", "test-post": "test",
                   "test-post/start": "launch", "config": "settings", "schedule": "settings",
                   "preview-views": "settings", "preview-reaction-prompt": "settings", "subscribers": "settings"}
        return user.can("automatic." + feature.get(action, ""))
    if path.startswith("/api/vpn"):
        if path.endswith("/gmail-settings"):
            return user.can("settings.gmail")
        if path.endswith("/history"):
            return user.can("vpn.history")
        if path.endswith(("/issue", "/email")):
            return user.can("vpn.issue")
        return user.can("vpn.settings") if path == "/api/vpn" or path.startswith(("/api/vpn/settings", "/api/vpn/records/")) else False
    if path == "/api/scenarios":
        return read and user.can("scenarios.view")
    if path.startswith("/api/scenarios/"):
        command = request.match_info.get("command")
        return user.can("scenarios.manage" if command in {"group", "template"} else "scenarios.run")
    if path.startswith("/api/"):
        parts = path.strip("/").split("/")
        if len(parts) == 3:
            service, verb = parts[1:]
            service = "btn" if service == "buttons" else service
            if service in SERVICES:
                operation = ("view" if verb == "job" and read else "manage" if verb in {"stop", "skip"}
                             else "create" if verb in {"start", "plan", "available", "cancel", "exclude", "options", "check", "click"}
                             else "")
                return user.can(f"orders.{service}.{operation}")
    return False


def digest(password, salt):
    return hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=16384, r=8, p=1).hex()


class PanelUsers:
    def __init__(self, directory):
        self.path = Path(directory) / "security" / "panel_users.json"
        self.records = read_json(self.path)
        self.lock = asyncio.Lock()
        self.password_checks = asyncio.Semaphore(2)

    async def authenticate(self, name, password):
        record = self.records.get(name)
        if not record or not isinstance(password, str) or len(password) > 256:
            return None
        async with self.password_checks:
            value = await asyncio.to_thread(digest, password, record["salt"])
        if self.records.get(name) is record and hmac.compare_digest(value, record["digest"]):
            return record["revision"]
        return None

    def update(self, name, value):
        records = dict(self.records)
        if value is None:
            records.pop(name)
        else:
            records[name] = value
        private_json(self.path, records)
        self.records = records

    @staticmethod
    def public(name, record):
        return {"username": name, "tabs": record["tabs"], "permissions": record["permissions"],
                "channels": record["channels"]}

    async def list(self, request):
        hub = request.app.get("automatic_hub")
        return web.json_response({"items": [self.public(name, record) for name, record in sorted(self.records.items())],
                                  "groups": GROUPS,
                                  "channels": [{"id": ident, "link": monitor.state["channel"]}
                                               for ident, monitor in hub.monitors.items()] if hub else []},
                                 headers={"Cache-Control": "no-store"})

    async def edit(self, request):
        try:
            body = await request.json()
            if not isinstance(body, dict):
                raise ValueError("Некорректные настройки пользователя")
            existing = request.match_info.get("username")
            raw_name = existing if existing is not None else body.get("username")
            if not isinstance(raw_name, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{3,32}", raw_name.strip()):
                raise ValueError("Username должен содержать от 3 до 32 латинских букв, цифр или знаков ._-")
            name = raw_name.strip().lower()
            if name == OWNER:
                raise ValueError("Пользователь admin зарезервирован")
            async with self.lock:
                old = self.records.get(name)
                if bool(old) != (existing is not None):
                    raise ValueError("Пользователь не найден" if existing else "Username уже занят")
                tabs, permissions, selected = body.get("tabs"), body.get("permissions"), body.get("channels")
                if not isinstance(tabs, list) or any(not isinstance(tab, str) or tab not in GROUPS for tab in tabs):
                    raise ValueError("Проверьте список вкладок")
                if not isinstance(permissions, list) or any(not isinstance(right, str) or right not in PERMISSIONS for right in permissions):
                    raise ValueError("Проверьте список прав")
                if selected is not None and (not isinstance(selected, list) or any(
                        not isinstance(ident, str) or not re.fullmatch(r"[0-9a-f]{16}", ident) for ident in selected)):
                    raise ValueError("Проверьте список каналов")
                record = {**(old or {}), "tabs": sorted(set(tabs)), "permissions": sorted(set(permissions)),
                          "channels": sorted(set(selected)) if selected is not None else None}
                password = body.get("password", "")
                if not old or password != "":
                    if not isinstance(password, str) or not 8 <= len(password) <= 256:
                        raise ValueError("Пароль должен содержать от 8 до 256 символов")
                    salt = secrets.token_hex(16)
                    record.update(salt=salt, digest=await asyncio.to_thread(digest, password, salt),
                                  revision=secrets.token_hex(16))
                self.update(name, record)
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        return web.json_response(self.public(name, record), status=200 if existing else 201)

    async def delete(self, request):
        async with self.lock:
            name = request.match_info["username"]
            if name not in self.records:
                return web.json_response({"error": "Пользователь не найден"}, status=404)
            self.update(name, None)
        return web.json_response({"ok": True})

    def register(self, app):
        app[STORE] = self
        app.router.add_get("/api/users", self.list)
        app.router.add_post("/api/users", self.edit)
        app.router.add_patch("/api/users/{username}", self.edit)
        app.router.add_delete("/api/users/{username}", self.delete)
