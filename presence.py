"""Operation-driven Telegram presence; no periodic online sessions."""
import asyncio
import json
import os
import time
from pathlib import Path

from aiohttp import web

_conn_locks = {}


async def ensure_connected(client, tries=3):
    """Если Telethon-клиент отвалился (Cannot send requests while disconnected) — переподключаем.
    Бросает ConnectionError, если за несколько попыток связи так и нет."""
    if client.is_connected():
        return
    lock = _conn_locks.setdefault(id(client), asyncio.Lock())
    async with lock:
        if client.is_connected():
            return
        last = None
        for i in range(tries):
            try:
                await asyncio.wait_for(client.connect(), 25)
                if client.is_connected():
                    return
            except Exception as e:
                last = e
            await asyncio.sleep(1 + i * 2)
        raise ConnectionError("нет связи с Telegram" + (f" ({type(last).__name__})" if last else ""))


async def _send(client, online):
    """Статус «в сети» / «не в сети». -> None при успехе, иначе текст ошибки."""
    from telethon.tl.functions.account import UpdateStatusRequest
    try:
        if online:
            await ensure_connected(client)
        await client(UpdateStatusRequest(offline=not online))
        return None
    except Exception as e:
        return f"{type(e).__name__}: {e}"[:120]


class PresenceKeeper:
    def __init__(self):
        self.get_clients = lambda: {}
        self.path = None
        self.state = {}      # имя -> {"last": ts|None, "next": ts, "count": n, "src": "auto"|"multi"}
        self.holds = {}      # имя -> сколько задач сейчас держат аккаунт в сети
        self.sessions = {}   # имя -> asyncio.Task фонового захода
        self.task = None

    # ---------- настройка / хранение ----------
    def configure(self, get_clients, path):
        self.get_clients, self.path = get_clients, Path(path)
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            self.state = {k: v for k, v in data.items() if isinstance(v, dict)}
        except Exception:
            self.state = {}

    def _save(self):
        if not self.path:
            return
        try:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.state, ensure_ascii=False, indent=1), encoding="utf-8")
            os.replace(tmp, self.path)
        except Exception as e:
            print(f"[PRESENCE] не удалось сохранить: {e}", flush=True)

    def _mark(self, name, src):
        """Remember explicit service presence without scheduling another visit."""
        now = time.time()
        st = self.state.setdefault(name, {})
        st.update(last=now, next=None, count=int(st.get("count", 0)) + 1, src=src)
        self._save()

    # ---------- удержание (используют и «Мульти», и фоновые заходы) ----------
    async def hold(self, name, client, src="multi"):
        """Выйти в сеть. Каждый hold обязательно парный к release. -> None или текст ошибки."""
        if getattr(client, 'demand_enabled', None) and client.demand_enabled():
            return None  # Tracked client owns online/offline for each operation.
        self.holds[name] = self.holds.get(name, 0) + 1
        err = await _send(client, True)
        if not err:
            self._mark(name, src)
        return err

    async def release(self, name, client):
        """Отпустить аккаунт; если больше никто не держит — выйти из сети. -> None или текст ошибки."""
        if getattr(client, 'demand_enabled', None) and client.demand_enabled():
            return None
        left = self.holds.get(name, 0) - 1
        if left > 0:
            self.holds[name] = left
            return None
        self.holds.pop(name, None)
        return await _send(client, False)

    # ---------- фоновый планировщик ----------
    def start(self):
        # Presence is driven only by service operations, never by a timer.
        return

    async def stop(self):
        tasks = [t for t in [self.task, *self.sessions.values()] if t]
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self.task = None

    # ---------- для интерфейса ----------
    def info(self, name):
        st = self.state.get(name) or {}
        return {"online": self.holds.get(name, 0) > 0, "last": st.get("last"),
                "next": None, "count": st.get("count", 0), "src": st.get("src")}


keeper = PresenceKeeper()


async def api_presence(request):
    names = sorted(set(keeper.state) | set(keeper.holds))
    items = [{"name": n, **keeper.info(n)} for n in names]
    return web.json_response({"items": items, "online": sum(1 for i in items if i["online"])})


def register(app):
    app.add_routes([web.get("/api/presence", api_presence)])
