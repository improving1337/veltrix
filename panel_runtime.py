"""Process and event loop safeguards for the web panel."""
import asyncio
import logging
import os
import threading
from contextlib import contextmanager


@contextmanager
def single_instance(root):
    """Hold an OS lock until shutdown. Never unlink a file another process may lock."""
    directory = root / "security"
    directory.mkdir(mode=0o700, exist_ok=True)
    with (directory / "panel.lock").open("a+b") as handle:
        try:
            if os.name == "nt":
                import msvcrt
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (BlockingIOError, PermissionError) as exc:
            raise RuntimeError("Не удалось заблокировать security/panel.lock. "
                               "Проверьте, не запущена ли уже панель из этой папки.") from exc
        yield


class SessionWarnings(logging.Filter):
    """Keep the first warning and count duplicates until the next report."""
    def __init__(self):
        super().__init__()
        self.count = 0
        self.lock = threading.Lock()

    def filter(self, record):
        if (record.levelno != logging.WARNING or not record.name.startswith("telethon.")
                or not record.getMessage().startswith(
                    "Security error while unpacking a received message: "
                    "Server replied with a wrong session ID")):
            return True
        with self.lock:
            self.count += 1
            return self.count == 1

    def report(self):
        with self.lock:
            count, self.count = self.count, 0
        if count > 1:
            logging.warning("[PANEL] Telethon: wrong session ID — всего %d, объединено повторов: %d",
                            count, count - 1)


async def monitor_loop(warnings):
    loop = asyncio.get_running_loop()
    report_at = loop.time() + 10
    while True:
        expected = loop.time() + 1
        await asyncio.sleep(1)
        now = loop.time()
        if now - expected >= 1:
            logging.warning("[PANEL] Задержка цикла событий %.2f с", now - expected)
        if now >= report_at:
            warnings.report()
            report_at = now + 10


async def diagnostics(app):
    warnings = SessionWarnings()
    handlers = list(logging.getLogger().handlers)
    for handler in handlers:
        handler.addFilter(warnings)
    task = asyncio.create_task(monitor_loop(warnings), name="panel-diagnostics")
    try:
        yield
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        for handler in handlers:
            handler.removeFilter(warnings)
        warnings.report()
