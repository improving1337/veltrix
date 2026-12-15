"""Validation and Telethon settings for per-account Telegram proxies."""
from urllib.parse import unquote, urlsplit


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
