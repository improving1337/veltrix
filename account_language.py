"""Plan and save Telegram session language changes without reconnecting accounts."""
import asyncio
import json
import random
import re
import time
from collections import Counter
from decimal import Decimal, InvalidOperation

from aiohttp import web

from account_security import private_json

LANGUAGE_ALIASES = {"ua": "uk", "kz": "kk"}


def normalize_language(value):
    if not isinstance(value, str):
        raise ValueError("Укажите код языка, например ru")
    value = value.strip().lower().replace("_", "-")
    if not re.fullmatch(r"[a-z]{2,3}(?:-[a-z0-9]{2,8})*", value) or len(value) > 32:
        raise ValueError("Укажите код языка, например ru")
    return LANGUAGE_ALIASES.get(value, value)


def session_language(account):
    code = getattr(getattr(account.client, "_init_request", None), "lang_code", None)
    if not code:
        return None
    try:
        return normalize_language(code)
    except ValueError:
        return code


def session_system_language(account):
    return getattr(getattr(account.client, "_init_request", None), "system_lang_code", None) or None


def save_language(directory, account, code, *, system_code=None):
    init = getattr(account.client, "_init_request", None)
    if init is None:
        raise ValueError("Параметры сессии недоступны")
    if session_language(account) == code and (system_code is None or session_system_language(account) == system_code):
        return False
    path = directory / (account.name + ".json")
    config = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(config, dict):
        raise ValueError("Повреждены настройки аккаунта")
    config["lang_code"] = code
    if system_code is not None:
        config["system_lang_code"] = system_code
    private_json(path, config)
    init.lang_code = code
    if system_code is not None:
        init.system_lang_code = system_code
    return True


def parse_shares(rows):
    if not isinstance(rows, list) or not 1 <= len(rows) <= 30:
        raise ValueError("Добавьте от 1 до 30 языков")
    shares = {}
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("Проверьте список языков")
        language = normalize_language(row.get("language"))
        if language in shares:
            raise ValueError(f"Язык {language} указан несколько раз")
        try:
            share = Decimal(str(row.get("percent")).strip().replace(",", "."))
        except InvalidOperation:
            raise ValueError("Укажите процент для каждого языка") from None
        if not share.is_finite() or not 0 < share <= 100 or share.as_tuple().exponent < -4:
            raise ValueError("Доля языка должна быть больше 0 и до 100%, до четырёх знаков после запятой")
        shares[language] = share
    if sum(shares.values()) != 100:
        raise ValueError("Сумма долей должна быть 100%")
    return shares


def plan_languages(current, shares):
    existing = Counter(current.values())
    exact = {code: len(current) * share / 100 for code, share in shares.items()}
    quotas = {code: int(count) for code, count in exact.items()}
    order = sorted(quotas, key=lambda code: (exact[code] - quotas[code], existing[code] > quotas[code]), reverse=True)
    for code in order[:len(current) - sum(quotas.values())]:
        quotas[code] += 1

    needed = quotas.copy()
    excess = []
    for name, code in sorted(current.items()):
        if needed.get(code, 0) > 0:
            needed[code] -= 1
        else:
            excess.append((name, code))
    destinations = (code for code, count in needed.items() for _ in range(count))
    changes = [(name, old, new) for (name, old), new in zip(excess, destinations)]
    return changes, {"total": len(current), "kept": len(current) - len(changes), "change_count": len(changes),
                     "targets": [{"language": code, "current": existing[code], "count": count}
                                 for code, count in quotas.items()]}


class SessionLanguages:
    def __init__(self, directory, accounts, lock):
        self.directory, self.accounts, self.lock = directory, accounts, lock
        self.job = None
        self.task = None

    def plan(self, payload):
        if not isinstance(payload, dict):
            raise ValueError("Проверьте параметры смены языка")
        low, high = payload.get("delay_min"), payload.get("delay_max")
        if type(low) is not int or type(high) is not int or not 0 <= low <= high <= 300:
            raise ValueError("Укажите диапазон задержки от 0 до 300 секунд")
        accounts = dict(self.accounts())
        if payload.get("all_russian") is True:
            target = ("ru", "ru")
            current = {name: (session_language(account), session_system_language(account))
                       for name, account in accounts.items() if getattr(account.client, "_init_request", None) is not None}
            changes, summary = plan_languages(current, {target: Decimal(100)})
            summary["targets"][0]["language"] = "ru"
            summary["all_russian"] = True
        else:
            shares = parse_shares(payload.get("languages"))
            current = {name: code for name, account in accounts.items() if (code := session_language(account)) is not None}
            language_changes, summary = plan_languages(current, shares)
            changes = [(name, (old, None), (new, None)) for name, old, new in language_changes]
        summary["unavailable"] = len(accounts) - len(current)
        return [(accounts[name], old, new) for name, old, new in changes], summary, (low, high)

    async def preview(self, request):
        try:
            _, summary, _ = self.plan(await request.json())
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        return web.json_response(summary)

    async def start(self, request):
        try:
            payload = await request.json()
            if not isinstance(payload, dict) or payload.get("confirmed") is not True:
                raise ValueError("Подтвердите смену языка")
            changes, summary, delay = self.plan(payload)
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        if self.task and not self.task.done():
            return web.json_response({"error": "Смена языка уже выполняется"}, status=409)
        self.job = {**summary, "running": bool(changes), "done": 0, "skipped": 0, "errors": [], "current": None}
        if changes:
            self.task = asyncio.create_task(self.run(changes, delay), name="session-language")
        return web.json_response({"job": self.job})

    async def run(self, changes, delay):
        job = self.job
        last_change = None
        try:
            for account, old, new in changes:
                job["current"] = account.name
                if last_change is not None:
                    await asyncio.sleep(max(0, last_change + random.uniform(*delay) - time.monotonic()))
                async with self.lock:
                    old_language, old_system = old
                    new_language, new_system = new
                    if (self.accounts().get(account.name) is not account
                            or session_language(account) != old_language
                            or (new_system is not None and session_system_language(account) != old_system)):
                        job["skipped"] += 1
                        continue
                    try:
                        save_language(self.directory, account, new_language, system_code=new_system)
                    except (OSError, ValueError) as exc:
                        job["errors"].append({"account": account.name, "message": type(exc).__name__})
                    else:
                        job["done"] += 1
                        last_change = time.monotonic()
        finally:
            job.update(running=False, current=None)

    async def status(self, request):
        return web.json_response({"job": self.job})

    async def close(self):
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)

    def register(self, app):
        app.router.add_get("/api/2fa/languages", self.status)
        app.router.add_post("/api/2fa/languages/preview", self.preview)
        app.router.add_post("/api/2fa/languages", self.start)
