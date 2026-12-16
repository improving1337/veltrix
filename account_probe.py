"""Spread per-account Telegram session checks across each day."""
import asyncio
import bisect
import time
from pathlib import Path

from account_security import private_json, read_json

DAY_SECONDS = 24 * 60 * 60


class AccountProbe:
    def __init__(self, directory, accounts, verify, clock=time.time):
        self.path = Path(directory) / 'security' / 'account_probe.json'
        self.accounts = accounts
        self.verify = verify
        self.clock = clock
        saved = read_json(self.path)
        self.state = saved if isinstance(saved, dict) else {}
        if not isinstance(self.state.get('checks'), dict):
            self.state['checks'] = {}

    def info(self, name):
        return self.state['checks'].get(name)

    def next_name(self, names):
        previous = self.state.get('last_name')
        index = bisect.bisect(names, previous) if isinstance(previous, str) else 0
        return names[index % len(names)]

    async def step(self):
        """Run at most one check and return seconds until the next scheduler pass."""
        accounts = self.accounts()
        names = sorted(accounts)
        if not names:
            return 60
        now = self.clock()
        due = self.state.get('next_due')
        last_started = self.state.get('last_started')
        if isinstance(last_started, (int, float)) and self.state.get('scheduled_count') != len(names):
            due = last_started + DAY_SECONDS / len(names)
            self.state['next_due'] = due
            self.state['scheduled_count'] = len(names)
        if isinstance(due, (int, float)) and due > now:
            return min(due - now, 60)
        name = self.next_name(names)
        account = accounts[name]
        started = self.clock()
        try:
            result = await self.verify(account)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            result = {'ok': False, 'kind': 'error', 'message': f'Ошибка проверки: {type(exc).__name__}'}
        if self.accounts().get(name) is account:
            self.state['checks'][name] = {'checked_at': self.clock(), **result}
        self.state['last_name'] = name
        self.state['last_started'] = started
        self.state['scheduled_count'] = len(names)
        self.state['next_due'] = started + DAY_SECONDS / len(names)
        self.state['checks'] = {key: value for key, value in self.state['checks'].items()
                                if key in self.accounts()}
        private_json(self.path, self.state)
        return max(0, self.state['next_due'] - self.clock())

    async def run(self):
        while True:
            await asyncio.sleep(await self.step())
