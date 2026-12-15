"""Per-account HTTP CONNECT settings shared by Telegram and HTTP services."""
from ipaddress import ip_address
from urllib.parse import urlsplit, unquote

from aiohttp import BasicAuth


class AccountProxy:
    def __init__(self, value):
        if not isinstance(value, str) or len(value) > 2048 or any(c.isspace() for c in value):
            raise ValueError
        url = urlsplit(value)
        host = ip_address(url.hostname or '')
        if (url.scheme != 'http' or not host.is_global or host.is_multicast or not url.port
                or url.path not in ('', '/') or url.query or url.fragment):
            raise ValueError
        self.address = f'[{host}]:{url.port}' if host.version == 6 else f'{host}:{url.port}'
        self.url = value
        self.http = {'proxy': 'http://' + self.address}
        user = password = None
        if url.username is not None:
            if not url.username or not url.password:
                raise ValueError
            user, password = (unquote(s, errors='strict') for s in (url.username, url.password))
            self.http['proxy_auth'] = BasicAuth(user, password, encoding='utf-8')
            # python-socks 2.7.2 serializes Basic credentials as Latin-1.
            user, password = (s.encode('utf-8').decode('latin1') for s in (user, password))
        self.telegram = ('http', str(host), url.port, True, user, password)
