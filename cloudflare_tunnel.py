"""Optional Cloudflare Tunnel for deployments without system services."""
import asyncio
import hashlib
import ipaddress
import logging
import os
import platform
import re
import shutil
import tempfile
from pathlib import Path

import aiohttp
from aiohttp import web

LOG = logging.getLogger(__name__)
LATEST_RELEASE = "https://api.github.com/repos/cloudflare/cloudflared/releases/latest"
ARCHITECTURES = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64", "armv7l": "arm"}
MAX_BINARY_SIZE = 100 * 1024 * 1024
TRUST_LOCAL_PROXY = web.AppKey("cloudflare_trust_local_proxy", bool)


@web.middleware
async def origin_scheme(request, handler):
    # Cloudflare provides these headers through the local connector.
    if request.app.get(TRUST_LOCAL_PROXY, False) and request.remote == "127.0.0.1":
        remote = request.headers.get("CF-Connecting-IP", "")
        try:
            remote = str(ipaddress.ip_address(remote))
        except ValueError:
            remote = request.remote
        scheme = request.headers.get("X-Forwarded-Proto")
        request = request.clone(remote=remote, scheme="https" if scheme == "https" else request.scheme)
    return await handler(request)


def release_binary(release, name):
    asset = next((item for item in release.get("assets", []) if item.get("name") == name), {})
    checksum = asset.get("digest") or ""
    url = asset.get("browser_download_url") or ""
    if not re.fullmatch(r"sha256:[a-f0-9]{64}", checksum) or not re.fullmatch(
            r"https://github\.com/cloudflare/cloudflared/releases/download/[\w.-]+/" + re.escape(name), url):
        raise ValueError("В официальном релизе GitHub отсутствует SHA-256 для этой сборки")
    return url, checksum.removeprefix("sha256:")


async def install_connector(destination, name):
    headers = {"User-Agent": "Veltrix-cloudflared"}
    timeout = aiohttp.ClientTimeout(total=90)
    async with aiohttp.ClientSession(headers=headers, timeout=timeout, trust_env=True) as session:
        async with session.get(LATEST_RELEASE) as response:
            response.raise_for_status()
            url, expected = release_binary(await response.json(), name)
        destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix=".cloudflared-", dir=destination.parent)
        path = Path(temporary)
        digest = hashlib.sha256()
        total = 0
        try:
            with os.fdopen(fd, "wb") as file:
                async with session.get(url) as response:
                    response.raise_for_status()
                    async for chunk in response.content.iter_chunked(256 * 1024):
                        total += len(chunk)
                        if total > MAX_BINARY_SIZE:
                            raise ValueError("Размер cloudflared превышает 100 МБ")
                        digest.update(chunk)
                        file.write(chunk)
            if digest.hexdigest() != expected:
                raise ValueError("Контрольная сумма cloudflared не совпала")
            path.chmod(0o700)
            path.replace(destination)
        finally:
            path.unlink(missing_ok=True)
    return destination


async def find_connector(root):
    executable = shutil.which("cloudflared")
    if executable:
        return executable
    local = root / ("cloudflared.exe" if os.name == "nt" else "cloudflared")
    if local.is_file():
        if os.name != "nt":
            local.chmod(local.stat().st_mode | 0o100)
        return str(local)
    architecture = ARCHITECTURES.get(platform.machine().lower())
    if platform.system() != "Linux" or not architecture:
        raise ValueError("Установите cloudflared вручную или загрузите бинарник рядом с main.py")
    name = "cloudflared-linux-" + architecture
    destination = root / "security" / name
    return str(destination if destination.is_file() else await install_connector(destination, name))


async def run_tunnel(root, token, port):
    backoff = 5
    while True:
        process = None
        try:
            executable = await find_connector(root)
            environment = {key: os.environ[key] for key in ("PATH", "HOME", "SYSTEMROOT", "SSL_CERT_FILE",
                           "SSL_CERT_DIR", "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY") if key in os.environ}
            environment["TUNNEL_TOKEN"] = token
            process = await asyncio.create_subprocess_exec(
                executable, "tunnel", "--no-autoupdate", "--protocol", "http2", "run",
                env=environment, cwd=root, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
            )
            LOG.info("[TUNNEL] cloudflared запущен. В Cloudflare укажите http://127.0.0.1:%s", port)
            async for line in process.stdout:
                message = line.decode(errors="replace").strip().replace(token, "[скрыто]")
                if message:
                    LOG.info("[TUNNEL] %s", message)
                    if "Registered tunnel connection" in message:
                        backoff = 5
            LOG.warning("[TUNNEL] cloudflared завершился с кодом %s", await process.wait())
        except aiohttp.ClientResponseError as exc:
            LOG.warning("[TUNNEL] GitHub вернул HTTP %s при загрузке cloudflared", exc.status)
        except (OSError, aiohttp.ClientError, TimeoutError, ValueError) as exc:
            detail = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
            LOG.warning("[TUNNEL] Не удалось запустить cloudflared: %s", detail.replace(token, "[скрыто]"))
        finally:
            if process is not None and process.returncode is None:
                try:
                    process.terminate()
                    await asyncio.wait_for(process.wait(), timeout=6)
                except ProcessLookupError:
                    pass
                except TimeoutError:
                    try:
                        process.kill()
                    except ProcessLookupError:
                        pass
                    await process.wait()
        await asyncio.sleep(backoff)
        backoff = min(60, backoff * 2)
