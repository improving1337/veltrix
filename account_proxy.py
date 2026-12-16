"""Validation and Telethon settings for per-account Telegram proxies."""
import asyncio
import json
import time
from pathlib import Path
from urllib.parse import unquote, urlsplit
from python_socks.async_.asyncio import Proxy


def parse_proxy(value):
    if not isinstance(value, str) or not value or len(value) > 512 or any(
            character.isspace() or ord(character) < 32 for character in value):
        raise ValueError("Укажите прокси: socks5://логин:пароль@хост:порт")
    try:
        parsed = urlsplit(value)
        host, port = parsed.hostname, parsed.port
    except ValueError:
        raise ValueError("Некорректный адрес прокси") from None
    scheme = parsed.scheme.lower()
    if (scheme not in {"socks5", "socks4", "http"} or not host or not port
            or parsed.path not in ("", "/") or parsed.query or parsed.fragment
            or (parsed.username is None) != (parsed.password is None)):
        raise ValueError("Прокси: socks5://логин:пароль@хост:порт или http://хост:порт")
    username = unquote(parsed.username) if parsed.username is not None else None
    password = unquote(parsed.password) if parsed.password is not None else None
    return scheme, host, port, True, username, password


def proxy_label(value):
    if not value:
        return "Не задан"
    scheme, host, port, *_ = parse_proxy(value)
    if ":" in host:
        host = f"[{host}]"
    return f"{scheme}://{host}:{port}"


def proxy_for_session(session, account_dir):
    """Use the panel's saved proxy when a standalone script opens its session."""
    config = Path(account_dir) / (Path(session).stem + ".json")
    if not config.exists():
        return None
    settings = json.loads(config.read_text(encoding="utf-8-sig"))
    if not isinstance(settings, dict):
        raise ValueError("Некорректный файл настроек аккаунта")
    value = settings.get("proxy")
    return parse_proxy(value) if value else None


async def probe_proxy(value, *, timeout=8):
    """Open a TCP connection to Telegram through the configured proxy."""
    parse_proxy(value)
    try:
        connection = await asyncio.wait_for(
            Proxy.from_url(value).connect(dest_host="149.154.167.50", dest_port=443, timeout=timeout),
            timeout=timeout + 1)
        connection.close()
        return True
    except asyncio.CancelledError:
        raise
    except Exception:
        return False


class ProxyHealth:
    def __init__(self, check=probe_proxy, ttl=20):
        self.check = check
        self.ttl = ttl
        self.cache = {}
        self.inflight = {}

    async def verify(self, value, *, fresh=False):
        parse_proxy(value)
        cached = self.cache.get(value)
        if not fresh and cached and time.monotonic() - cached[0] < self.ttl:
            return cached[1]
        task = self.inflight.get(value)
        if task is None:
            task = asyncio.create_task(self.check(value))
            self.inflight[value] = task
        try:
            works = bool(await asyncio.shield(task))
            self.cache[value] = (time.monotonic(), works)
            return works
        finally:
            if task.done() and self.inflight.get(value) is task:
                self.inflight.pop(value, None)
