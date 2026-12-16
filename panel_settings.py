"""Persist shared panel preferences."""
import re
from pathlib import Path

from aiohttp import web

from panel_users import access
from template_library import atomic_json_save, json_load

TABS = {'accounts', 'freezes', 'examples', 'upload', 'twofa', 'messages', 'orders', 'miniapp', 'cs3bet', 'automatic', 'vpn', 'scenarios'}
DEFAULTS = {'hidden_tabs': [], 'view_spread': 10, 'reaction_spread': 20, 'search_workers': 5,
            'history_periods_days': [1, 7, 14], 'deploy_phone_prefix': '',
            'profile_group': 'https://t.me/minecraft_beseda764',
            'autopilot_for_new_accounts': False, 'inbox_enabled': True, 'inbox_russian_only': False, 'cs3bet_enabled': True,
            'force_russian_sessions': True, 'connect_on_demand': True}


class PanelSettings:
    def __init__(self, directory):
        self.path = Path(directory) / 'panel_settings.json'
        saved = json_load(self.path)
        self.values = {key: saved.get(key, default) for key, default in DEFAULTS.items()}
        self.values['connect_on_demand'] = True
        self.on_change = None
        if 'cs3bet_enabled' not in saved:
            self.values['cs3bet_enabled'] = 'cs3bet' not in saved.get('hidden_tabs', [])
        self.values['hidden_tabs'] = [tab for tab in self.values['hidden_tabs']
                                      if isinstance(tab, str) and tab in TABS]

    def get(self):
        return self.values.copy()

    def telegram_language_options(self):
        return {'lang_code': 'ru', 'system_lang_code': 'ru'} if self.values['force_russian_sessions'] else {}

    def visible(self, request):
        if access(request).can_any("settings.view", "settings.edit"):
            return self.get()
        return {key: self.values[key] for key in ("autopilot_for_new_accounts", "deploy_phone_prefix")}

    async def read(self, request):
        return web.json_response(self.visible(request))

    async def update(self, request):
        payload = await request.json()
        if not isinstance(payload, dict):
            return web.json_response({'error': 'Некорректные настройки'}, status=400)
        if not access(request).can("settings.edit"):
            permitted = {"autopilot_for_new_accounts", "deploy_phone_prefix"}
            if not set(payload) <= permitted:
                return web.json_response({'error': 'Недостаточно прав для изменения настроек панели'}, status=403)
        values = self.get()
        periods = payload.get('history_periods_days', values['history_periods_days'])
        if (not isinstance(periods, list) or not periods
                or any(type(days) not in (int, float) or not 0 < days < float('inf') for days in periods)):
            return web.json_response({'error': 'Укажите положительные периоды истории в днях'}, status=400)
        values['history_periods_days'] = sorted(set(periods))
        for key in ('view_spread', 'reaction_spread'):
            value = payload.get(key, values[key])
            if type(value) is not int or not 0 <= value <= 100:
                return web.json_response({'error': 'Значение должно быть от 0 до 100'}, status=400)
            values[key] = value
        workers = payload.get('search_workers', values['search_workers'])
        if type(workers) is not int or workers < 1:
            return web.json_response({'error': 'Число аккаунтов для поиска должно быть целым и не меньше 1'},
                                     status=400)
        values['search_workers'] = workers
        for key in ('autopilot_for_new_accounts', 'inbox_enabled', 'inbox_russian_only', 'cs3bet_enabled', 'force_russian_sessions', 'connect_on_demand'):
            value = payload.get(key, values[key])
            if type(value) is not bool:
                return web.json_response({'error': 'Некорректное значение переключателя'}, status=400)
            values[key] = value
        values['connect_on_demand'] = True
        prefix = payload.get('deploy_phone_prefix', values['deploy_phone_prefix'])
        if not isinstance(prefix, str) or not re.fullmatch(r'\+?[0-9]{0,14}', prefix.strip()):
            return web.json_response({'error': 'Введите префикс из цифр, можно с плюсом в начале'}, status=400)
        values['deploy_phone_prefix'] = prefix.strip()
        tabs = payload.get('hidden_tabs', values['hidden_tabs'])
        group = payload.get('profile_group', values['profile_group'])
        if not isinstance(tabs, list) or any(not isinstance(tab, str) or tab not in TABS for tab in tabs):
            return web.json_response({'error': 'Некорректный список вкладок'}, status=400)
        if not isinstance(group, str) or len(group) > 300:
            return web.json_response({'error': 'Некорректная ссылка группы'}, status=400)
        values.update(hidden_tabs=sorted(set(tabs)), profile_group=group.strip() or DEFAULTS['profile_group'])
        atomic_json_save(self.path, values)
        previous = self.values
        self.values = values
        if self.on_change:
            await self.on_change(previous, values)
        return web.json_response(self.visible(request))
