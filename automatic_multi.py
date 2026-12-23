"""Multi-channel coordinator for the existing per-channel Monitor.

Every public channel has its own persisted Monitor state and its own 24-hour
post windows. Channel registration is persisted separately and legacy single-
channel automatic_state.json is transparently reused on upgrade.
"""
import asyncio
import hashlib
import json
import logging
import math
from html import escape
from pathlib import Path
from time import monotonic

from aiohttp import web

import panel_users
from automatic import (MAX_PARALLEL_ACTIONS, MOSCOW, MembershipRequests, Monitor, clean_link,
                       parse_timestamp, utc_now, within_window)
from comment_agents import CommentAgents

LOG = logging.getLogger(__name__)
MAX_CHANNELS = 100


class _JsonRequest:
    """Use the existing Monitor HTTP handlers without rewriting their logic."""
    def __init__(self, payload=None):
        self.payload = payload or {}

    async def json(self):
        return self.payload


def channel_key(link):
    return hashlib.sha256(link.lower().encode('utf-8')).hexdigest()[:16]


class Hub:
    def __init__(self, directory, clients, account_ids=None, preferences=None,
                 giveaway_order=None, stop_giveaway_order=None, public_account_count=None, comment_candidates=None):
        self.directory = Path(directory)
        self.registry_path = self.directory / 'automatic_channels.json'
        self.clients = clients
        self.account_ids = account_ids
        self.preferences = preferences
        self.giveaway_order = giveaway_order
        self.stop_giveaway_order = stop_giveaway_order
        self.public_account_count = public_account_count or (lambda: 0)
        self.monitors = {}
        self.on_discovery = None
        self.on_post = None
        # Shared cross-channel limits, so adding channels does not multiply the
        # number of simultaneous Telegram actions / DeepSeek HTTP requests.
        self.action_semaphore = asyncio.Semaphore(MAX_PARALLEL_ACTIONS)
        self.analysis_semaphore = asyncio.Semaphore(2)
        self.agents = (CommentAgents(directory, comment_candidates, self.analysis_semaphore)
                       if comment_candidates is not None else None)
        self.membership_requests = MembershipRequests()
        self.order = []
        self.lock = asyncio.Lock()
        self.load()

    def load(self):
        entries = []
        if self.registry_path.exists():
            try:
                raw = json.loads(self.registry_path.read_text(encoding='utf-8'))
                entries = raw.get('channels', []) if isinstance(raw, dict) else []
            except (ValueError, OSError):
                LOG.exception('Cannot load automatic channels registry')
        else:
            # Upgrade from the one-channel system. Preserve every historical post
            # and action status in the original JSON, without resetting its cursor.
            old_path = self.directory / 'automatic_state.json'
            if old_path.exists():
                try:
                    old = json.loads(old_path.read_text(encoding='utf-8'))
                    if old.get('channel'):
                        entries = [old['channel']]
                except (ValueError, OSError):
                    LOG.exception('Cannot load legacy automatic state')
        for item in entries:
            link = item.get('channel') if isinstance(item, dict) else item
            try:
                self._add_local(clean_link(link))
            except web.HTTPBadRequest:
                LOG.warning('Skipping invalid automatic channel: %s', link)
        self.save()

    def storage_for(self, link):
        legacy = self.directory / 'automatic_state.json'
        if legacy.exists():
            try:
                old = json.loads(legacy.read_text(encoding='utf-8'))
                if str(old.get('channel', '')).lower() == link.lower():
                    return legacy
            except (OSError, ValueError):
                pass
        return self.directory / 'automatic_channels' / f'{channel_key(link)}.json'

    def _add_local(self, link):
        ident = channel_key(link)
        if ident not in self.monitors:
            mon = Monitor(self.storage_for(link), self.clients, self.account_ids,
                          env_directory=self.directory, preferences=self.preferences)
            mon.on_discovery = lambda: self.on_discovery and self.on_discovery(ident)
            mon.on_post = lambda link, mid: self.on_post and self.on_post(link, mid)
            mon.action_semaphore = self.action_semaphore
            mon.analysis_semaphore = self.analysis_semaphore
            if self.agents is not None:
                mon.on_publication = self.agents.new_publication
            mon.membership_requests = self.membership_requests
            mon.giveaway_order = self.giveaway_order
            mon.stop_giveaway_order = self.stop_giveaway_order
            mon.public_account_count = self.public_account_count
            # A stored monitor for this channel may have been stopped and removed
            # from registry; the same JSON is recovered if it is later re-added.
            self.monitors[ident] = mon
            self.order.append(ident)
        return ident

    def save(self):
        self.registry_path.parent.mkdir(parents=True, exist_ok=True)
        path = self.registry_path.with_suffix('.tmp')
        records = [{'id': ident, 'channel': self.monitors[ident].state['channel']}
                   for ident in self.order]
        path.write_text(json.dumps({'version': 1, 'channels': records}, ensure_ascii=False, indent=2), encoding='utf-8')
        path.replace(self.registry_path)

    @staticmethod
    def _channel_health(mon, now, connected):
        if not mon.state['active']:
            return '🔴 выключен'
        if not mon.monitoring():
            return '🔴 мониторинг остановлен'
        if mon.discovery_after > now:
            return f'🟡 пауза Telegram ещё {math.ceil(mon.discovery_after - now)} с'
        if not connected:
            return '🔴 нет подключения к Telegram'
        if mon.state.get('error'):
            return '🟡 ошибка мониторинга'
        if mon.last_discovery_success is None:
            return '🟡 ждём первое чтение'
        age = max(0, int(now - mon.last_discovery_success))
        if age >= 10:
            return f'🟡 задержка · канал прочитан {age} с назад'
        mode = '' if mon.state.get('execute_plan') else ' · только наблюдение'
        return f'🟢 готов · канал прочитан {age} с назад{mode}'

    def bot_status(self, page):
        """Read only the current page of active post snapshots for the owner bot."""
        now = utc_now()
        monitors = list(self.monitors.values())
        posts = [(parse_timestamp(post['post_date']), mon, post)
                 for mon in monitors for post in mon.state['posts']
                 if not post.get('missing') and within_window(post, now)]
        posts.sort(key=lambda item: (item[0], item[2]['post_id']), reverse=True)
        size = 6
        channel_size = 10
        channel_pages = math.ceil(len(monitors) / channel_size)
        pages = max(1, channel_pages, math.ceil(len(posts) / size))
        page = min(max(0, page), pages - 1)
        lines = ['🤖 <b>Автопилот</b> · ' + now.astimezone(MOSCOW).strftime('%H:%M:%S МСК'),
                 '<b>Готовность к новым постам</b>']
        if not monitors:
            lines.append('Нет подключённых каналов.')
        else:
            connected = bool(self.clients())
            tick = monotonic()
            start = page % channel_pages * channel_size
            for mon in monitors[start:start + channel_size]:
                name = escape(mon.state['channel'].rstrip('/').split('/')[-1])
                lines.append(f"@{name} — {self._channel_health(mon, tick, connected)}")
        lines.append(f"\nАктивные посты: {len(posts)}")
        if not posts:
            lines.append('Сейчас нет активных постов.')
        elif page * size >= len(posts):
            lines.append('Посты показаны на предыдущих страницах.')
        for _, mon, post in posts[page * size:(page + 1) * size]:
            data = mon.snapshot_post(post, now)
            channel = mon.state['channel']
            ident = int(data['post_id'])
            link = escape(channel.rstrip('/'))
            label = escape(channel.rstrip('/').split('/')[-1])
            paused = not mon.monitoring() or not data['execution_enabled']
            title = f'<a href="{link}/{ident}">@{label} · пост №{ident}</a>'
            lines.extend(['', title + (' · пауза' if paused else '')])
            for key, name, field in (('views', '👁 Просмотры', 'view_target'),
                                     ('reactions', '❤️ Реакции', 'reaction_target'),
                                     ('reposts', '↗️ Репосты', 'repost_target')):
                summary = data['execution_' + key]
                target = summary['target'] or data.get(field) or 0
                due = parse_timestamp(summary['next_due_at'])
                if target and summary['done'] >= target:
                    status = 'готово'
                elif paused:
                    status = 'пауза'
                elif summary['running']:
                    started = parse_timestamp(summary['sending_since'])
                    if started:
                        elapsed = max(0, int((now - started).total_seconds()))
                        status = f'ждём ответ Telegram · {elapsed} с'
                    else:
                        status = 'подготовка к отправке'
                elif due and due <= now and summary.get('after_views'):
                    status = f"ждём просмотры · {data['execution_views']['done']} из {summary['after_views']}"
                elif due:
                    seconds = math.ceil((due - now).total_seconds())
                    hours, rest = divmod(seconds, 3600)
                    minutes, secs = divmod(rest, 60)
                    status = f'через {hours:02}:{minutes:02}:{secs:02}' if seconds > 0 else (f'задержка запуска · {-seconds} с' if seconds < 0 else 'ожидает запуска')
                elif key == 'reactions' and (data.get('suggestion') or {}).get('status') == 'pending':
                    status = 'готовится план'
                elif summary['errors'] and not summary['pending']:
                    status = 'завершено с ошибками'
                else:
                    status = 'время не назначено' if target else 'нет плана'
                if summary['errors']:
                    status += f" · ошибок: {summary['errors']}"
                lines.append(f"{name} <b>{summary['done']}/{target}</b> · {status}")
        if pages > 1:
            lines.append(f'\nСтраница {page + 1}/{pages}')
        return '\n'.join(lines), page, pages

    def snapshot(self, request=None):
        user = panel_users.access(request)
        items = []
        for ident in self.order:
            if not user.can("automatic.view") or not user.channel(ident):
                continue
            mon = self.monitors[ident]
            item = mon.snapshot()
            item['id'] = ident
            if not user.can("automatic.settings"):
                for field in ('prompt_defaults', 'system_prompt', 'repost_prompt', 'emoji_prompt', 'poll_prompt', 'reaction_prompt', 'allowed_reactions', 'hours', 'view_activity', 'view_day2_pct',
                              'morning_peak', 'opening_views_pct', 'next_hours_pct', 'giveaway_limit'):
                    item.pop(field, None)
            items.append(item)
        return {
            'server_now': utc_now().isoformat(), 'channels': items,
            'channel_count': len(items),
            'active_channels': sum(x['monitoring'] for x in items),
            'connected_accounts': items[0]['connected_accounts'] if items else len(self.clients()),
            'active_posts_count': sum(x['active_posts_count'] for x in items),
        }

    def hint(self, channel_id, username, message_id, grouped_id=None, date=None):
        """Coalesce notifications from multiple readers. Verify posts via normal discovery."""
        by_name = channel_key("https://t.me/" + username) if username else None
        for ident, mon in self.monitors.items():
            if not mon.state["active"]:
                continue
            if (not channel_id or mon.telegram_channel_id != channel_id) and ident != by_name:
                continue
            if message_id > max(mon.last_hint, mon.state.get("last_post_id") or 0):
                mon.last_hint = message_id
                mon.discovery_wakeup.set()
            if message_id > (mon.state.get("last_post_id") or 0):
                mon.alert_post(message_id, grouped_id, date)

    def lookup(self, ident):
        mon = self.monitors.get(ident)
        if mon is None:
            raise web.HTTPNotFound(text=json.dumps({'error': 'Канал не найден'}, ensure_ascii=False), content_type='application/json')
        return mon

    async def get(self, request):
        return web.json_response(self.snapshot(request))

    async def add(self, request):
        payload = await request.json()
        link = clean_link(payload.get('channel'))
        async with self.lock:
            ident = channel_key(link)
            user = panel_users.access(request)
            if ident in self.monitors and not (user.channel(ident) and user.can("automatic.control")):
                raise web.HTTPForbidden(text="Недостаточно прав для этого канала")
            if ident not in self.monitors and len(self.order) >= MAX_CHANNELS:
                raise web.HTTPBadRequest(text=json.dumps({'error': f'Максимум {MAX_CHANNELS} каналов'}, ensure_ascii=False), content_type='application/json')
            # Reusing an existing channel is idempotent and doesn't reset history.
            new = ident not in self.monitors
            if new:
                self._add_local(link)
                self.monitors[ident].state['channel'] = link
                self.save()
                if not user.channel(ident):
                    registry = request.app[panel_users.STORE]
                    async with registry.lock:
                        name, revision = request[panel_users.IDENTITY]
                        record = registry.records.get(name)
                        if record and record["revision"] == revision and record["channels"] is not None:
                            selected = sorted(set(record["channels"]) | {ident})
                            registry.update(name, {**record, "channels": selected})
                            user.channels = selected
            mon = self.monitors[ident]
            # Start monitoring immediately after a link is committed. Failure
            # leaves channel in list, with a retry available from UI.
            if not mon.state['active']:
                try:
                    await mon.start(_JsonRequest({'channel': link}))
                except Exception as exc:
                    mon.state['error'] = str(exc)[:500]
                    mon.state['active'] = False
                    await mon.persist()
        return web.json_response(self.snapshot(request))

    async def remove(self, request):
        ident = request.match_info['id']
        async with self.lock:
            mon = self.lookup(ident)
            await mon.stop(_JsonRequest())
            if self.agents is not None:
                await self.agents.cancel(mon.state['channel'])
            self.order.remove(ident)
            self.monitors.pop(ident)
            # Keep per-channel history file if user later re-adds this channel.
            self.save()
        return web.json_response(self.snapshot(request))

    async def channel_start(self, request):
        mon = self.lookup(request.match_info['id'])
        await mon.start(_JsonRequest({'channel': mon.state['channel']}))
        return web.json_response(self.snapshot(request))

    async def channel_stop(self, request):
        mon = self.lookup(request.match_info['id'])
        await mon.stop(_JsonRequest())
        if self.agents is not None:
            await self.agents.cancel(mon.state['channel'])
        return web.json_response(self.snapshot(request))

    async def channel_config(self, request):
        mon = self.lookup(request.match_info['id'])
        payload = await request.json()
        await mon.configure(_JsonRequest({
            'hours': payload.get('hours', mon.state['hours']),
            'view_activity': payload.get('view_activity', mon.state['view_activity']),
            'view_day2_pct': payload.get('view_day2_pct', mon.state['view_day2_pct']),
            'morning_peak': payload.get('morning_peak', mon.state['morning_peak']),
            'opening_views_pct': payload.get('opening_views_pct', mon.state['opening_views_pct']),
            'next_hours_pct': payload.get('next_hours_pct', mon.state['next_hours_pct']),
            'view_mode': payload.get('view_mode', mon.state['view_mode']),
            'max_views': payload.get('max_views', mon.state['max_views']),
            **{key: payload[key] for key in ('max_reposts', 'system_prompt', 'repost_prompt', 'emoji_prompt', 'poll_prompt')
               if key in payload},
            'max_reactions': payload.get('max_reactions', mon.state['max_reactions']),
            'execute_plan': payload.get('execute_plan', mon.state['execute_plan']),
            'giveaway_entries': payload.get('giveaway_entries', mon.state['giveaway_entries']),
            'giveaway_limit': payload.get('giveaway_limit', mon.state['giveaway_limit']),
            'views_enabled': payload.get('views_enabled', mon.state['views_enabled']),
            'subscribers_only': payload.get('subscribers_only', mon.state['subscribers_only']),
            'allowed_reactions': payload.get('allowed_reactions', mon.state['allowed_reactions']),
            'reaction_prompt': payload.get('reaction_prompt', mon.state['reaction_prompt']),
        }))
        return web.json_response(self.snapshot(request))

    async def channel_schedule(self, request):
        response = await self.lookup(request.match_info['id']).configure_schedule(request)
        return response if response.status != 200 else web.json_response(self.snapshot(request))

    async def refresh_subscribers(self, request):
        monitor = self.lookup(request.match_info['id'])
        await monitor.refresh_subscriber_roster(monitor.state['channel'], force=True)
        return web.json_response(self.snapshot(request))

    async def preview_reaction_prompt(self, request):
        return await self.lookup(request.match_info['id']).preview_reaction_prompt(request)

    async def preview_views(self, request):
        return await self.lookup(request.match_info['id']).preview_views(request)

    async def test_post(self, request):
        return await self.lookup(request.match_info['id']).test_post(request)

    async def launch_test_post(self, request):
        return await self.lookup(request.match_info['id']).test_post(request, launch=True)

    async def start_all(self, request):
        failures = {}
        for ident in list(self.order):
            mon = self.monitors[ident]
            if mon.monitoring():
                continue
            try:
                await mon.start(_JsonRequest({'channel': mon.state['channel']}))
            except Exception as exc:
                failures[ident] = str(exc)[:250]
                mon.state['error'] = failures[ident]
                await mon.persist()
        data = self.snapshot(request)
        data['start_errors'] = failures
        return web.json_response(data)

    async def stop_all(self, request):
        for ident in list(self.order):
            await self.monitors[ident].stop(_JsonRequest())
        if self.agents is not None:
            await self.agents.cancel()
        return web.json_response(self.snapshot(request))

    async def startup(self, app):
        if self.agents is not None:
            self.agents.resume(mon.state['channel'] for mon in self.monitors.values() if mon.state['active'])
        for mon in self.monitors.values():
            if mon.state['active'] and mon.state['channel']:
                mon.task = asyncio.create_task(mon.loop())
                for post in mon.state['posts']:
                    if (post.get('suggestion') or {}).get('status') == 'pending':
                        mon.request_analysis(post['post_id'])

    async def shutdown(self, app):
        await asyncio.gather(*(mon.close() for mon in self.monitors.values()))
        if self.agents is not None:
            await self.agents.cancel(preserve_pending=True)
        self.save()


def register(app, clients, directory, account_ids=None, preferences=None,
             giveaway_order=None, stop_giveaway_order=None, public_account_count=None, comment_candidates=None):
    hub = Hub(directory, clients, account_ids, preferences, giveaway_order, stop_giveaway_order,
              public_account_count, comment_candidates)
    if hub.agents is not None:
        hub.agents.register(app)
    app['automatic_hub'] = hub
    app.on_startup.append(hub.startup)
    app.on_cleanup.append(hub.shutdown)
    app.router.add_get('/api/automatic', hub.get)
    app.router.add_post('/api/automatic/channels', hub.add)
    app.router.add_delete('/api/automatic/channels/{id}', hub.remove)
    app.router.add_post('/api/automatic/channels/{id}/start', hub.channel_start)
    app.router.add_post('/api/automatic/channels/{id}/stop', hub.channel_stop)
    app.router.add_post('/api/automatic/channels/{id}/config', hub.channel_config)
    app.router.add_post('/api/automatic/channels/{id}/schedule', hub.channel_schedule)
    app.router.add_post('/api/automatic/channels/{id}/preview-views', hub.preview_views)
    app.router.add_post('/api/automatic/channels/{id}/test-post', hub.test_post)
    app.router.add_post('/api/automatic/channels/{id}/test-post/start', hub.launch_test_post)
    app.router.add_post('/api/automatic/channels/{id}/subscribers', hub.refresh_subscribers)
    app.router.add_post('/api/automatic/channels/{id}/preview-reaction-prompt', hub.preview_reaction_prompt)
    app.router.add_post('/api/automatic/start-all', hub.start_all)
    app.router.add_post('/api/automatic/stop-all', hub.stop_all)
