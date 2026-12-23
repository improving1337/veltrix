import asyncio
import json
import random
import tempfile
import threading
import unittest
from pathlib import Path
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from aiohttp import web
from telethon import types
from telethon.errors import FloodWaitError
import automatic
from automatic_multi import Hub, _JsonRequest, channel_key


class ViewCurveTests(unittest.TestCase):
    def test_next_schedule_skips_overdue_and_finished_actions(self):
        now = datetime(2026, 12, 8, tzinfo=timezone.utc)
        plan = {'actions': [
            dict(status=status, due=(now + timedelta(seconds=offset)).isoformat())
            for status, offset in [('pending', -60), ('done', 5), ('pending', 80), ('pending', 18)]]}
        summary = automatic.execution_summary(plan, now)
        self.assertEqual(summary['next_scheduled_at'], (now + timedelta(seconds=18)).isoformat())
        self.assertIsNone(automatic.execution_summary(plan, now + timedelta(minutes=2))['next_scheduled_at'])


    def test_reactions_follow_completed_views_and_catch_up_after_delay(self):
        now = datetime(2026, 12, 8, tzinfo=timezone.utc)
        views = {'actions': [
            dict(account=i, status='pending', due=(now + timedelta(minutes=i)).isoformat())
            for i in range(100)]}
        reactions = {'actions': [
            dict(account=i, status='pending', due=now.isoformat()) for i in range(10)]}
        pool = set(range(100))
        changed, ready = automatic.sync_reactions(views, reactions, now, pool)
        self.assertTrue(changed)
        self.assertEqual(ready, {0})
        for action in views['actions'][:50]:
            action['status'] = 'done'
        reactions['actions'][0]['status'] = 'done'
        later = now + timedelta(hours=2)
        changed, ready = automatic.sync_reactions(views, reactions, later, pool)
        self.assertFalse(changed)
        self.assertEqual(ready, {1, 2, 3, 4})
        for action in views['actions']:
            action['status'] = 'done'
        self.assertEqual(automatic.sync_reactions(views, reactions, later, pool)[1], set(range(1, 10)))
        self.assertEqual(automatic.sync_reactions({'actions': []}, reactions, later, pool), (False, None))


    def test_hybrid_reaction_intervals_vary_but_survive_restart(self):
        now = datetime(2026, 12, 8, tzinfo=timezone.utc)
        views = {'actions': [dict(account=i, status='done' if i < 50 else 'pending',
                                  due=(now + timedelta(seconds=i)).isoformat()) for i in range(100)]}
        reactions = {'actions': [dict(account=i, status='pending', due=now.isoformat()) for i in range(10)]}
        schedules = []
        for seed in ('post1', 'post2'):
            _, ready = automatic.sync_reactions(views, reactions, now, {}, timing_seed=seed)
            self.assertEqual(len(ready), 5)
            restored = json.loads(json.dumps(reactions))
            self.assertFalse(automatic.sync_reactions(views, restored, now, {}, timing_seed=seed)[0])
            times = [(automatic.parse_timestamp(a['due']) - now).total_seconds() for a in reactions['actions']]
            self.assertEqual(times[0], 0)
            self.assertEqual([t // 10 for t in times], list(range(10)))
            schedules.append(times)
        self.assertNotEqual(*schedules)

    def test_hybrid_opening_matches_scheduled_views_and_keeps_a_morning_rise(self):
        for hour, bounds in ((0, (30, 32)), (6, (33, 35)), (14, (36, 38)), (23, (33, 35))):
            with self.subTest(hour=hour):
                published = datetime(2026, 12, 8, hour, tzinfo=automatic.MOSCOW)
                rng = MagicMock()
                rng.randint.side_effect = bounds
                rng.uniform.return_value = 0
                weights, opening = automatic.hybrid_view_profile(published, 8.5, rng)
                _, upper = automatic.hybrid_view_profile(published, 8.5, rng)
                rng.randint.assert_called_with(*bounds)
                self.assertEqual((opening, upper), bounds)
                counts = automatic.view_counts(10000, weights, None, opening)
                slots = automatic.timed_slots(10000, weights, published, published,
                                              opening_pct=opening, hybrid_views=True)
                by_hour = [0] * 48
                for slot in slots:
                    age = automatic.parse_timestamp(slot) - published
                    by_hour[int(age.total_seconds() // 3600)] += 1
                self.assertEqual((counts[0], sum(counts)), (100 * opening, 10000))
                self.assertEqual(counts, by_hour)
                self.assertEqual(sum(automatic.parse_timestamp(s) < published + timedelta(seconds=10)
                                     for s in slots), 15 * opening)
                self.assertEqual(sum(automatic.parse_timestamp(s) < published + timedelta(seconds=30)
                                     for s in slots), 30 * opening)
                ages = [(automatic.parse_timestamp(s) - published).total_seconds() for s in slots]
                quarters = [sum(30 + i * 892.5 <= age < 30 + (i + 1) * 892.5 for age in ages)
                            for i in range(4)]
                self.assertEqual(quarters, sorted(quarters, reverse=True))
                self.assertAlmostEqual(sum(3540 <= age < 3600 for age in ages),
                                       counts[1] / 60, delta=3)
                self.assertGreater(counts[23], counts[24])
                if hour == 0:
                    rounded = automatic.view_counts(250, weights, None, opening)
                    morning_peak = max(rounded[7:9])
                    self.assertGreaterEqual(morning_peak - rounded[5], 3)
                    self.assertGreaterEqual(morning_peak - rounded[10], 3)

    def test_hybrid_evening_falls_to_moscow_night_then_recovers(self):
        for hour in (20, 21, 22):
            local = datetime(2026, 12, 22, hour, 20, tzinfo=automatic.MOSCOW)
            for seed in range(20):
                with self.subTest(hour=hour, seed=seed):
                    weights, opening = automatic.hybrid_view_profile(
                        local.astimezone(timezone.utc), 8.5, random.Random(seed))
                    counts = automatic.view_counts(461, weights, None, opening)
                    self.assertEqual(sum(counts), 461)
                    self.assertGreater(counts[1], .45 * counts[0])
                    self.assertEqual(counts[:6], sorted(counts[:6], reverse=True))
                    trough = 24 + 4 - hour
                    self.assertLessEqual(counts[trough], 7)
                    self.assertLess(counts[trough], counts[trough - 3])
                    self.assertGreater(counts[trough + 4], 2 * counts[trough])
                    self.assertGreater(counts[trough + 4], counts[trough + 8])

    def test_hybrid_second_hour_does_not_accelerate_after_opening(self):
        for hour in range(24):
            published = datetime(2026, 12, 22, hour, tzinfo=automatic.MOSCOW)
            for seed in range(10):
                weights, opening = automatic.hybrid_view_profile(published, 8.5, random.Random(seed))
                counts = automatic.view_counts(10000, weights, None, opening)
                self.assertLessEqual(counts[1], 70 * opening)
                self.assertEqual(sum(counts), 10000)

    def test_late_evening_hybrid_has_an_early_tail_and_visible_morning_rise(self):
        published = datetime(2026, 12, 8, 22, 1, tzinfo=automatic.MOSCOW)
        rng = MagicMock(randint=lambda *_: 36, uniform=lambda *_: 0)
        weights, opening = automatic.hybrid_view_profile(published, 8.5, rng)
        counts = automatic.view_counts(2500, weights, None, opening)
        self.assertEqual((counts[0], sum(counts)), (900, 2500))
        self.assertGreaterEqual(counts[1], 200)
        self.assertGreater(counts[1], counts[2])
        self.assertGreater(counts[2], counts[3])
        self.assertGreater(counts[9], counts[8])
        self.assertGreater(counts[10], counts[9])
        self.assertGreater(counts[10], counts[11])

    def test_hybrid_hourly_variation_preserves_opening_and_total(self):
        published = datetime(2026, 12, 8, 22, 1, tzinfo=automatic.MOSCOW)
        plans = []
        for seed in (4, 11):
            rng = random.Random(seed)
            rng.randint = lambda *_: 36
            weights, opening = automatic.hybrid_view_profile(published, 8.5, rng)
            counts = automatic.view_counts(3000, weights, None, opening)
            self.assertEqual((counts[0], sum(counts)), (1080, 3000))
            self.assertGreater(max(counts[9:11]), counts[7])
            plans.append(counts)
        self.assertNotEqual(plans[0][2:8], plans[1][2:8])
        self.assertNotEqual(plans[0][16:24], plans[1][16:24])

    def test_fixed_opening_share_matches_chart_and_schedule(self):
        published = datetime(2026, 11, 27, 5, tzinfo=automatic.MOSCOW)
        curve = automatic.view_curve(published, automatic.DEFAULT_VIEW_ACTIVITY, random.Random(1), morning_peak=9)
        counts = automatic.view_counts(100, curve, 10, opening_pct=23)
        slots = automatic.timed_slots(100, curve, published.isoformat(), published, day2_pct=10, opening_pct=23)
        opening = sum(automatic.parse_timestamp(slot) < published + timedelta(hours=1) for slot in slots)
        self.assertEqual((counts[0], opening, len(slots), sum(counts[24:])), (23, 23, 100, 10))

    @staticmethod
    def counts(hour, minute=0, seed=1, day=25, total=200):
        published = datetime(2026, 11, day, hour, minute, tzinfo=automatic.MOSCOW)
        curve = automatic.view_curve(published, automatic.DEFAULT_VIEW_ACTIVITY, random.Random(seed))
        return automatic.view_counts(total, curve, 10)

    def test_moscow_peaks_and_smooth_night_transition(self):
        for hour in (0, 3, 5, 10, 15, 20, 23):
            with self.subTest(hour=hour):
                counts = self.counts(hour)
                self.assertEqual(len(counts), 48)
                self.assertEqual((sum(counts[:24]), sum(counts[24:])), (180, 20))
                if hour in (0, 3, 5, 23):
                    peak = max(range(24), key=counts.__getitem__)
                    self.assertIn((hour + peak) % 24, (7, 8, 9))
        before, after = self.counts(22, 59), self.counts(23)
        self.assertLessEqual(sum(abs(a - b) for a, b in zip(before, after)), 6)
        self.assertGreater(self.counts(0)[0], self.counts(3)[0])
        self.assertGreater(self.counts(20)[0], self.counts(10)[0])
        self.assertGreater(self.counts(15)[4], self.counts(15)[2])

    def test_each_post_gets_a_new_shape_and_small_counts_are_conserved(self):
        self.assertNotEqual(self.counts(22, 30, 1), self.counts(22, 30, 2, 26))
        for total in (1, 5, 11, 25, 30):
            self.assertEqual(sum(self.counts(23, total=total)), total)

    def test_late_schedule_respects_remaining_window(self):
        published = datetime(2026, 11, 25, 0, tzinfo=automatic.MOSCOW)
        curve = automatic.view_curve(published, automatic.DEFAULT_VIEW_ACTIVITY, random.Random(1))
        later = published + timedelta(hours=27)
        due = automatic.timed_slots(10, curve, published, later, day2_pct=10)
        self.assertEqual(len(due), 10)
        self.assertTrue(all(later <= automatic.parse_timestamp(slot) < published + timedelta(hours=48)
                            for slot in due))
        self.assertEqual(automatic.timed_slots(10, curve, published, later, day2_pct=0), [])


class RepostBudgetTests(unittest.TestCase):
    def test_ordinary_news_giveaway_and_long_term_impact(self):
        with patch('automatic.random.randint', side_effect=lambda low, high: high):
            routine = automatic.repost_percent('Игрок дал короткое интервью.\n\nРеклама: розыгрыш приза.', {})
            major = automatic.repost_percent('Команда объявила о закрытии состава.', {})
            giveaway = automatic.repost_percent('Запускаем розыгрыш трёх билетов.', {})
            ai = automatic.repost_percent('Вышло заявление организаторов.', {'repost_priority': 'major'})
        self.assertEqual([routine, major, giveaway, ai], [1.5, 4, 5, 4])
        self.assertEqual(automatic.repost_target(200, routine), 3)
        self.assertEqual(automatic.repost_target(29, giveaway), 1)
        self.assertEqual(automatic.repost_target(9, giveaway), 1)
        for views in range(200):
            for percent in range(1, 6):
                self.assertLessEqual(automatic.repost_target(views, percent), max(1, views // 20))


class AutopilotTests(unittest.IsolatedAsyncioTestCase):
    async def test_slow_save_keeps_loop_responsive_and_coalesces_newer_snapshots(self):
        mon = self.monitor
        original = mon._write_snapshot
        loop = asyncio.get_running_loop()
        entered, release = asyncio.Event(), threading.Event()
        writes = []

        def write(payload):
            writes.append(json.loads(b''.join(payload))['last_post_id'])
            loop.call_soon_threadsafe(entered.set)
            if not release.wait(3):
                raise TimeoutError('event loop stalled')
            original(payload)

        with patch.object(mon, '_write_snapshot', write):
            mon.state['last_post_id'] = 1
            first = asyncio.create_task(mon.persist())
            try:
                await asyncio.wait_for(entered.wait(), 2)
                first.cancel()
                mon.state['last_post_id'] = 2
                second = asyncio.create_task(mon.persist())
                await asyncio.sleep(0)
                mon.state['last_post_id'] = 3
                third = asyncio.create_task(mon.persist())
                await asyncio.sleep(0)
                self.assertEqual(writes, [1])
            finally:
                release.set()
            with self.assertRaises(asyncio.CancelledError):
                await first
            await asyncio.gather(second, third)
        self.assertEqual(writes, [1, 3])
        self.assertEqual(json.loads(mon.storage.read_bytes())['last_post_id'], 3)

    async def test_dispatch_persists_batch_before_sending_and_retries_failed_storage(self):
        mon = self.monitor
        mon.state.update(channel='https://t.me/example', active=True, execute_plan=True,
                         max_views=100, max_reactions=0)
        post = mon.add_post(self.message(1, 'Test'), self.now.isoformat())
        mon.account_ids = MagicMock(side_effect=lambda: {n: int(n) for n in self.clients})
        mon.clients = MagicMock(side_effect=lambda: self.clients)
        mon.perform_action = AsyncMock()
        with patch('automatic.utc_now', return_value=self.now + timedelta(minutes=45)):
            with patch.object(mon, '_write_snapshot', side_effect=OSError('disk full')):
                with self.assertRaises(OSError):
                    await mon.dispatch_actions()
            actions = post['execution']['views']['actions']
            self.assertTrue(actions)
            self.assertTrue(all(a['status'] == 'pending' for a in actions))
            self.assertFalse(mon.action_tasks)
            for action in actions:
                action['due'] = self.now.isoformat()
            mon.account_ids.reset_mock()
            mon.clients.reset_mock()
            with patch.object(mon, '_write_snapshot', wraps=mon._write_snapshot) as write:
                await mon.dispatch_actions()
                write.assert_called_once()
            self.assertLessEqual(mon.account_ids.call_count, 3)
            self.assertLessEqual(mon.clients.call_count, 2)
            stored = json.loads(mon.storage.read_bytes())['posts'][0]['execution']['views']['actions']
            self.assertEqual(sum(a['status'] == 'running' for a in stored), automatic.MAX_PARALLEL_ACTIONS)
            await asyncio.gather(*mon.action_tasks.values())
            self.assertEqual(mon.perform_action.await_count, automatic.MAX_PARALLEL_ACTIONS)

    async def test_history_cache_keeps_live_updates_and_drops_trimmed_posts(self):
        mon = self.monitor
        old, fresh = self.post(1, age=72), self.post(2, age=0)
        old['settings'] = fresh['settings'] = mon.capture_settings()
        mon.state['posts'] = [old, fresh]
        with patch('automatic.utc_now', return_value=self.now):
            await mon.persist()
            cached = mon.archived_posts[id(old)]
            fresh['post_text'] = 'После обновления 🔥'
            await mon.persist()
            self.assertIs(mon.archived_posts[id(old)], cached)
            self.assertEqual(json.loads(mon.storage.read_bytes())['posts'], [old, fresh])
            mon.state['posts'] = [fresh]
            await mon.persist()
            self.assertFalse(mon.archived_posts)
            self.assertEqual(json.loads(mon.storage.read_bytes())['posts'], [fresh])

    async def test_first_reaction_gets_next_free_slot_without_booking_backlog(self):
        mon = self.monitor
        mon.state.update(active=True, channel='https://t.me/example', execute_plan=True,
                         max_views=80, max_reactions=8, view_mode='hybrid')
        mon.action_semaphore = asyncio.Semaphore(1)
        post = mon.add_post(self.message(2, 'Пост'), self.now.isoformat())
        post['repost_pct'] = 0
        post['suggestion'] = automatic.validated_reaction_plan({}, 8)
        now = self.now + timedelta(minutes=5)
        entered, release = asyncio.Event(), asyncio.Event()

        async def send(*args):
            entered.set()
            await release.wait()
            return ('ok', 'sent')

        with (patch('automatic.utc_now', return_value=now),
              patch('posts.ReactionJoiner._join', side_effect=send) as react,
              patch('posts.ViewsJoiner._join', new_callable=AsyncMock) as view):
            await mon.action_semaphore.acquire()
            await mon.dispatch_actions()
            self.assertFalse(mon.action_tasks)
            snapshot = mon.snapshot_post(post, now)
            self.assertEqual(snapshot['execution_reactions']['running'], 0)
            self.assertEqual(snapshot['execution_views']['running'], 0)
            mon.action_semaphore.release()
            await mon.dispatch_actions()
            await asyncio.wait_for(entered.wait(), 1)
            await mon.dispatch_actions()
            snapshot = mon.snapshot_post(post, now)
            self.assertEqual(snapshot['execution_reactions']['sending_since'], now.isoformat())
            self.assertEqual(len(mon.action_tasks), 1)
            self.assertEqual(sum(snapshot['model_reaction_hours']), 8)
            self.assertEqual(len(snapshot['model_reaction_hours']), 48)
            view.assert_not_awaited()
            react.assert_awaited_once()
            release.set()
            await asyncio.gather(*mon.action_tasks.values())
            self.assertFalse(mon.action_semaphore.locked())
            self.assertEqual(mon.snapshot_post(post, now)['execution_reactions']['done'], 1)

    async def test_reaction_timeout_releases_capacity_and_does_not_repeat(self):
        mon = self.monitor
        mon.state.update(active=True, channel='https://t.me/example', execute_plan=True,
                         max_views=0, max_reactions=1)
        mon.action_semaphore = asyncio.Semaphore(1)
        post = mon.add_post(self.message(1, 'Текст'), self.now.isoformat())
        post['suggestion'] = automatic.validated_reaction_plan({}, 1)
        post['repost_pct'] = 0

        async def hang(*args):
            await asyncio.Event().wait()

        with (patch('automatic.utc_now', return_value=self.now),
              patch('automatic.ACTION_TIMEOUT', .02),
              patch('posts.ReactionJoiner._join', side_effect=hang) as send):
            await mon.dispatch_actions()
            await asyncio.gather(*mon.action_tasks.values())
            await mon.dispatch_actions()
            send.assert_awaited_once()
            self.assertFalse(mon.action_semaphore.locked())
            self.assertEqual(post['execution']['reactions']['actions'][0]['status'], 'unknown')

    async def test_discovery_timeout_recovers_and_analysis_precedes_old_stats(self):
        mon = self.monitor
        mon.state.update(active=True, channel='https://t.me/example', last_post_id=1,
                         posts=[self.post(1)], execute_plan=False)
        mon.request_analysis = MagicMock()
        async def hang(*args, **kwargs):
            await asyncio.Event().wait()
        reader = SimpleNamespace(get_input_entity=AsyncMock(), get_messages=hang)
        self.clients = {'reader': reader}
        with patch('automatic.utc_now', return_value=self.now), patch('automatic.DISCOVERY_TIMEOUT', .02):
            await mon.refresh()
            self.assertIn('не ответил', mon.state['error'])
            self.assertEqual(mon.state['last_post_id'], 1)
            reader.get_messages = AsyncMock(return_value=[self.message(2, 'Новый')])
            mon.sample_existing = AsyncMock(side_effect=TimeoutError())
            await mon.refresh()
            self.assertEqual(mon.state['last_post_id'], 2)
            mon.request_analysis.assert_any_call(2)
            mon.sample_existing = AsyncMock()
            await mon.refresh()
            self.assertFalse(mon.state['error'])
            self.assertEqual([p['post_id'] for p in mon.state['posts']], [1, 2])

    async def test_panel_spreads_are_frozen_for_each_post(self):
        mon = self.monitor
        settings = {'view_spread': 25, 'reaction_spread': 30}
        mon.preferences = lambda: settings
        mon.state.update(max_views=40, max_reactions=20)
        with patch('automatic.random.randint', side_effect=lambda lo, hi: lo):
            old = mon.add_post(self.message(1, 'Test'), self.now.isoformat())
            settings.update(view_spread=0, reaction_spread=0)
            self.assertEqual(mon.view_target(old), 30)
            self.assertEqual(old['reaction_budget'], 14)
            new = mon.add_post(self.message(2, 'Test'), self.now.isoformat())
            self.assertEqual(mon.view_target(new), 40)
            self.assertEqual(new['reaction_budget'], 20)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.clients = {str(i): object() for i in range(100)}
        self.monitor = automatic.Monitor(self.root/'channel.json', lambda:self.clients)
        self.now = datetime(2026,11,17,12,tzinfo=timezone.utc)

    async def asyncTearDown(self):
        await self.monitor.close()
        self.temp.cleanup()

    def post(self, ident=1, age=1):
        return {'post_id':ident,'post_date':(self.now-timedelta(hours=age)).isoformat(),
                'post_text':'Test','samples':[],'execution':{},'suggestion':None}

    def message(self, ident, text):
        return SimpleNamespace(id=ident, message=text, date=self.now)

    async def test_compact_giveaway_deadline_is_independent_of_the_one_day_schedule(self):
        from giveaway import giveaway_deadline

        published = datetime(2026, 12, 5, 12, tzinfo=automatic.MOSCOW)
        deadline = datetime(2026, 12, 10, 22, tzinfo=automatic.MOSCOW)
        text = 'Розыгрыш\nНажать кнопку ❤️\n⏱Итоги 10.12.22:00⏱'
        self.assertEqual(giveaway_deadline(text, published), deadline)
        self.assertEqual(giveaway_deadline('Итоги 10.12.22', published).year, 2022)
        self.assertEqual(giveaway_deadline('Итоги 10.12.2026 в 22:00', published), deadline)
        message = self.message(38, text)
        message.date = published
        message.reply_markup = types.ReplyInlineMarkup([types.KeyboardInlineButtonRow([
            types.KeyboardInlineButton('❤️', types.InlineButtonTypeCallback(b'entry')),
        ])])
        mon = self.monitor
        mon.state.update(channel='https://t.me/example', giveaway_entries=True, execute_plan=True)
        mon.giveaway_order = AsyncMock(return_value={'items': [{'account': 'public'}]})
        post = mon.add_post(message, published.isoformat())
        with patch('automatic.utc_now', return_value=published):
            await mon.queue_giveaways()
        cutoff = published + timedelta(days=1)
        self.assertEqual(mon.giveaway_order.await_args.args[3], cutoff.timestamp())
        self.assertEqual(automatic.parse_timestamp(post['giveaway']['schedule_deadline']), cutoff)
        self.assertEqual(mon.snapshot_post(post, cutoff)['giveaway']['status'], 'queued')
        self.assertEqual(mon.snapshot_post(post, deadline)['giveaway']['status'], 'expired')

        self.clients = {'reader': SimpleNamespace(get_messages=AsyncMock(return_value=message))}
        with (patch('automatic.utc_now', return_value=deadline),
              patch.object(mon, 'analyze', AsyncMock())):
            response = await mon.test_post(_JsonRequest({'link': 'https://t.me/example/38'}))
            result = json.loads(response.text)
            self.assertEqual(result['giveaway']['note'], 'Розыгрыш завершён')
            self.assertIsNone(result['plan'])

        post['giveaway']['deadline'] = '2022-12-10T00:00:00+03:00'
        mon.save()
        restored = automatic.Monitor(mon.storage, lambda: self.clients)
        self.assertEqual(automatic.parse_timestamp(restored.find_post(38)['giveaway']['deadline']), deadline)

    async def test_giveaway_reads_hidden_sponsors_and_queues_once(self):
        mon = self.monitor
        mon.state.update(channel='https://t.me/example', giveaway_entries=True, execute_plan=True)
        post_time = datetime(2026, 11, 26, 7, 0, tzinfo=timezone.utc)
        text = 'Условия розыгрыша:\nПодписаться на СПОНСОРА(https://t.me/test) и @second\nНажать кнопку ❤️\nИтоги 26.11 в 11:11'
        message = self.message(7,text)
        message.date = post_time
        message.reply_markup = types.ReplyInlineMarkup([
            types.KeyboardInlineButtonRow([
                types.KeyboardInlineButton('❤️', types.InlineButtonTypeCallback(b'enter')),
            ]),
        ])
        post = mon.add_post(message,post_time.isoformat())
        mon.giveaway_order = AsyncMock(return_value={'items':[{'account':'public'}]})
        with patch('automatic.utc_now', return_value=post_time):
            await mon.queue_giveaways()
            await mon.queue_giveaways()
        self.assertEqual(post['giveaway']['status'],'queued')
        mon.giveaway_order.assert_awaited_once()
        _, link, channels, deadline, heart, dependencies, limit = mon.giveaway_order.await_args.args
        self.assertEqual(dependencies, [])
        self.assertEqual(limit, 0)
        self.assertEqual(channels,['https://t.me/test','@second'])
        self.assertEqual(link,'https://t.me/example/7')
        self.assertTrue(heart)
        self.assertEqual(datetime.fromtimestamp(deadline,timezone.utc).isoformat(),'2026-11-26T08:11:00+00:00')
        from giveaway import giveaway_deadline
        self.assertEqual(giveaway_deadline('Итоги через 3 дня',post_time).timestamp()-post_time.timestamp(),259200)

    async def test_rich_article_reads_and_queues_from_one_random_connected_account(self):
        import multi

        published = self.now
        plain = types.TextPlain
        href = types.TextUrl(plain('СПОНСОР'), 'https://t.me/sponsor', 0)
        label = types.TextCustomEmoji(123, '❤️')
        result_time = published + timedelta(days=3)
        action = types.InlineButtonTypeCallback(b'enter')
        article = types.RichMessage([
            types.PageBlockTitle(types.TextBold(plain('Условия розыгрыша'))),
            types.PageBlockOrderedList([
                types.PageListOrderedItemText(types.TextConcat([plain('Подписаться на '), href])),
                types.PageListOrderedItemBlocks([
                    types.PageBlockParagraph(plain('Нажать')),
                    types.PageBlockParagraph(types.TextConcat([plain('кнопку '), label])),
                ]),
            ]),
            types.PageBlockParagraph(types.TextConcat([
                plain('Итоги '), types.TextDate(plain('дата'), result_time),
            ])),
            types.PageBlockButtonRow([types.PageButton(label, action)]),
        ], [], [])
        message = types.Message(7, types.PeerChannel(12), date=published, message='', post=True, rich_message=article)
        disconnected = SimpleNamespace(is_connected=lambda: False)
        other = SimpleNamespace(is_connected=lambda: True, get_entity=AsyncMock())
        entity = types.InputPeerChannel(12, 34)
        selected = AsyncMock()
        selected.is_connected = lambda: True
        selected.get_input_entity.return_value = entity
        selected.get_entity.return_value = entity
        selected.get_messages.side_effect = [[message], message]
        del selected.iter_messages
        self.clients = {'offline': disconnected, 'other': other, 'chosen': selected}
        mon = self.monitor
        mon.state.update(active=True, channel='https://t.me/example', last_post_id=6,
                         giveaway_entries=True, execute_plan=True)
        mon.giveaway_order = AsyncMock(return_value={'items': [{'account': 'public'}]})
        mon.request_analysis = lambda post_id: None
        with (patch('automatic.utc_now', return_value=published),
              patch('automatic.random.choice', return_value=selected) as choose):
            await mon.refresh()
        choose.assert_called_once_with((other, selected))
        other.get_entity.assert_not_called()
        selected.get_input_entity.assert_awaited_once_with('example')
        selected.get_messages.assert_awaited_once_with(entity, limit=1)
        post = mon.find_post(7)
        self.assertIn('СПОНСОР(https://t.me/sponsor)', post['post_text'])
        self.assertEqual(post['giveaway']['status'], 'queued')
        _, link, channels, deadline, heart, dependencies, _ = mon.giveaway_order.await_args.args
        self.assertEqual(dependencies, [])
        self.assertEqual(automatic.parse_timestamp(post['giveaway']['deadline']), result_time)
        self.assertEqual((link, channels, deadline, heart),
                         ('https://t.me/example/7', ['https://t.me/sponsor'], (published + timedelta(days=1)).timestamp(), True))

        state, _ = await multi.click_first_button(selected, 'example', 7, {
            'giveaway_deadline': deadline, 'giveaway_heart': True,
        })
        self.assertEqual(state, 'ok')
        request, = selected.await_args.args
        self.assertEqual((request.peer, request.msg_id, request.data), (entity, 7, b'enter'))
        selected.get_messages.side_effect = None
        selected.get_messages.return_value = message
        selected.return_value = SimpleNamespace(message='Вы не подписаны на спонсора')
        state, note = await multi.click_first_button(selected, 'example', 7, {
            'giveaway_deadline': deadline, 'giveaway_heart': True,
        })
        self.assertEqual((state, note), ('err', 'Вы не подписаны на спонсора'))

    async def test_queued_giveaway_still_dispatches_its_autopilot_view_plan(self):
        mon = self.monitor
        mon.state.update(active=True, channel='https://t.me/example', view_mode='realistic',
                         execute_plan=True, max_views=2, max_reactions=4)
        message = self.message(18, 'Условия розыгрыша: поставьте ❤️')
        post = mon.add_post(message, self.now.isoformat())
        post['giveaway'] = {'status': 'queued', 'order_id': 'existing-order'}
        post['view_budget'] = {'base': 2, 'target': 2}
        post['repost_pct'] = 10
        post['suggestion'] = automatic.validated_reaction_plan(post['reaction_context'], 4)
        with (patch('automatic.utc_now', return_value=self.now),
              patch('automatic.timed_slots', return_value=[self.now.isoformat()] * 2),
              patch('posts.ViewsJoiner._join', AsyncMock(return_value=('ok', 'просмотр'))) as send):
            await mon.dispatch_actions()
            await asyncio.gather(*mon.action_tasks.values())
            await mon.dispatch_actions()
        self.assertEqual(send.await_count, 2)
        self.assertTrue(all(call.args[2] == ('example', 18) for call in send.await_args_list))
        self.assertEqual(set(post['execution']), {'views'})
        result = mon.snapshot_post(post, self.now)
        self.assertEqual(result['execution_views']['done'], 2)
        self.assertEqual(result['execution_views']['target'], 2)
        self.assertEqual(result['giveaway']['order_id'], 'existing-order')

    async def test_button_type_classifies_ads_and_unlabelled_giveaways(self):
        mon = self.monitor
        mon.state.update(giveaway_entries=True, execute_plan=True)
        url = types.KeyboardInlineButton('Участвовать', types.InlineButtonTypeUrl('https://example.org'))
        callback = types.KeyboardInlineButton('Участвовать', types.InlineButtonTypeCallback(b'g'))
        ad = self.message(1, 'Условия розыгрыша: нажмите кнопку.\nИтоги через 3 дня')
        ad.reply_markup = types.ReplyInlineMarkup([types.KeyboardInlineButtonRow([url])])
        entry = self.message(2, '🎁 AK-47\nИтоги через 3 дня')
        entry.reply_markup = types.ReplyInlineMarkup([types.KeyboardInlineButtonRow([url, callback])])
        ad_post = mon.add_post(ad, self.now.isoformat())
        entry_post = mon.add_post(entry, self.now.isoformat())
        self.assertEqual(ad_post['reaction_context']['post_kind'], 'ad')
        self.assertNotIn('giveaway', ad_post)
        self.assertEqual(entry_post['button_kind'], 'giveaway')
        self.assertEqual(entry_post['giveaway']['status'], 'pending')

    async def test_linked_giveaways_parse_hidden_post_and_sponsor_and_reject_cycles(self):
        mon = self.monitor
        mon.state.update(channel='https://t.me/example', giveaway_entries=True, execute_plan=True)
        markup = types.ReplyInlineMarkup([types.KeyboardInlineButtonRow([
            types.KeyboardInlineButton('Участвовать', types.InlineButtonTypeCallback(b'g')),
        ])])
        root = self.message(8, 'Поучаствовать тут и подписаться на @sponsor\nИтоги через 3 дня')
        root.entities = [types.MessageEntityTextUrl(root.message.index('тут'), 3, 'https://t.me/child/12')]
        root.reply_markup = markup
        child = self.message(12, 'Поучаствовать тут (t.me/grand/14)\nПодписаться на @second\nИтоги через 2 дня')
        child.reply_markup = markup
        grand = self.message(14, 'Нажмите кнопку\nИтоги через 1 день')
        grand.reply_markup = markup
        post = mon.add_post(root, self.now.isoformat())
        reader = SimpleNamespace(get_messages=AsyncMock(side_effect=[child, grand]))
        mon.giveaway_order = AsyncMock(return_value={'items': [{'account': 'public'}]})
        with patch('automatic.utc_now', return_value=self.now):
            await mon.queue_giveaways(reader)
        self.assertEqual(post['giveaway']['related_count'], 2)
        _, _, channels, _, _, dependencies, _ = mon.giveaway_order.await_args.args
        self.assertEqual(channels, ['@sponsor'])
        self.assertEqual([(dep['link'], dep['channels']) for dep in dependencies],
                         [('https://t.me/grand/14', []), ('https://t.me/child/12', ['@second'])])
        self.assertEqual([call.args for call in reader.get_messages.await_args_list], [('child',), ('grand',)])
        self.assertEqual(automatic.parse_timestamp(post['giveaway']['schedule_deadline']), self.now + timedelta(days=1))

        child.message = 'Поучаствовать тут (t.me/example/8)\nИтоги через 1 день'
        reader.get_messages.side_effect = [child]
        post['giveaway']['status'] = 'pending'
        mon.giveaway_order.reset_mock()
        with patch('automatic.utc_now', return_value=self.now):
            await mon.queue_giveaways(reader)
        self.assertIn('Цикл', post['giveaway']['note'])
        mon.giveaway_order.assert_not_called()

    async def test_post_preview_does_not_create_jobs_and_skips_bot_start(self):
        mon = self.monitor
        mon.state.update(channel='https://t.me/example', giveaway_limit=3, execute_plan=True, max_reactions=10)
        mon.public_account_count = lambda: 7
        child = self.message(15, 'Нажать кнопку ❤️\nИтоги через 1 день')
        child.reply_markup = types.ReplyInlineMarkup([types.KeyboardInlineButtonRow([
            types.KeyboardInlineButton('❤️', types.InlineButtonTypeCallback(b'entry')),
        ])])
        self.clients = {'reader': SimpleNamespace(get_messages=AsyncMock(return_value=child))}
        request = _JsonRequest({
            'text': 'Поучаствовать тут(t.me/linked/15), подписаться на @sponsor и запустить бота (t.me/anotherbot)\nИтоги через 2 дня',
            'button': 'action',
        })
        mon.giveaway_order = AsyncMock()
        with (patch('automatic.utc_now', return_value=self.now),
              patch('automatic.env_value', return_value=''),
              patch.object(mon, 'channel_reactions', AsyncMock(return_value={'❤️', '👍'})),
              patch.object(mon, 'dispatch_actions', AsyncMock()) as dispatch):
            response = await mon.test_post(request)
        result = json.loads(response.text)
        self.assertEqual(result['kind'], 'giveaway')
        self.assertEqual(result['plan']['service'], 'Саб+Уч и Уч')
        self.assertEqual(result['plan']['accounts'], 3)
        self.assertEqual(result['plan']['deadline'], (self.now + timedelta(days=1)).timestamp())
        self.assertEqual(result['plan']['steps'][0]['subscribe'], ['@sponsor', 'https://t.me/example', 'https://t.me/linked'])
        self.assertEqual(result['plan']['steps'][-1]['subscribe'], [])
        self.assertEqual(result['plan']['steps'][-1]['skipped_conditions'], ['Запуск бота'])
        self.assertEqual(mon.state['posts'], [])
        self.assertFalse(mon.storage.exists())
        mon.giveaway_order.assert_not_awaited()
        dispatch.assert_not_awaited()

    async def test_launch_from_post_uses_selected_count_and_shared_giveaway_order(self):
        mon = self.monitor
        post = self.message(15, 'Подписаться на @sponsor\nНажать кнопку ❤️\nИтоги через 1 день')
        post.reply_markup = types.ReplyInlineMarkup([types.KeyboardInlineButtonRow([
            types.KeyboardInlineButton('❤️', types.InlineButtonTypeCallback(b'entry')),
        ])])
        self.clients = {'reader': SimpleNamespace(get_messages=AsyncMock(return_value=post))}
        link = 'https://t.me/example/15'
        order_id = mon.giveaway_order_id(link)
        mon.giveaway_order = AsyncMock(return_value={'id': order_id, 'items': [{}, {}], 'seq': 54})
        with (patch('automatic.utc_now', return_value=self.now),
              patch.object(mon, 'analyze', AsyncMock()) as analyze):
            invalid = await mon.test_post(_JsonRequest({'text': 'test', 'count': 2}), launch=True)
            response = await mon.test_post(_JsonRequest({'link': link, 'count': 2}), launch=True)
        self.assertEqual(invalid.status, 400)
        self.assertEqual(json.loads(response.text)['job'], {'id': order_id, 'seq': 54, 'accounts': 2})
        arguments = mon.giveaway_order.await_args
        self.assertEqual(arguments.args[:3], (order_id, link, ['@sponsor']))
        self.assertEqual(arguments.args[6], 2)
        self.assertTrue(arguments.kwargs['exact_count'])
        analyze.assert_not_awaited()

    async def test_album_creates_one_post_and_uses_its_caption(self):
        first = self.message(10, '')
        caption = self.message(11, 'Текст альбома')
        third = self.message(12, '')
        for item in (first, caption, third):
            item.grouped_id = 123456
        ordinary = self.message(13, 'Следующий пост')
        client = SimpleNamespace(get_messages=AsyncMock(return_value=[first, caption, third]))
        publications = await self.monitor.discover_publications(client, 'channel', [first, caption, third, ordinary])
        self.assertEqual(sorted(msg.id for msg in publications), [11, 13])
        self.assertEqual((await self.monitor.resolve_album(client, 'channel', third)).id, 11)
        post = self.monitor.add_post(caption, self.now.isoformat())
        self.assertEqual((post['post_text'], post['grouped_id']), ('Текст альбома', 123456))

    async def test_linked_preview_keeps_named_invite_and_skips_deep_link(self):
        mon = self.monitor
        mon.state['channel'] = 'https://t.me/cs2lab'
        root = self.message(1106, '🎁 Розыгрыш Tooth Fairy\n'
                            '1️⃣ Подписаться на @giveaway_CS2 (https://t.me/+AFtsDS7cdEQ3MDQy)\n'
                            '2️⃣ Поучаствовать тут (https://t.me/giveaway_CS2/1100)\n'
                            '3️⃣ Нажать кнопку ❤️\nИтоги через 1 день')
        child = self.message(1100, '🎉 Розыгрыш Breakthrough\n'
                             '— Подписаться [сюда](https://t.me/+jAatlvrLjEtiMGQy)\n'
                             '— Зайти [сюда](https://t.me/StabilityGame?start=rf_EGKXKL57) и забрать подарок\n'
                             '— Переслать пост другу\nИтоги через 2 дня')
        for message in (root, child):
            message.reply_markup = types.ReplyInlineMarkup([types.KeyboardInlineButtonRow([
                types.KeyboardInlineButton('❤️', types.InlineButtonTypeCallback(b'entry')),
            ])])
        self.clients = {'reader': SimpleNamespace(get_messages=AsyncMock(side_effect=[root, child]))}
        with (patch('automatic.utc_now', return_value=self.now),
              patch('automatic.env_value', return_value=''),
              patch.object(mon, 'channel_reactions', AsyncMock(return_value={'❤️'}))):
            result = json.loads((await mon.test_post(_JsonRequest({'link': 'https://t.me/cs2lab/1106'}))).text)
        first, second = result['plan']['steps']
        self.assertEqual([first['post'], second['post']], ['https://t.me/giveaway_cs2/1100', 'https://t.me/cs2lab/1106'])
        self.assertEqual(first['subscribe'], ['https://t.me/+AFtsDS7cdEQ3MDQy', 'https://t.me/+jAatlvrLjEtiMGQy',
                                              'https://t.me/cs2lab'])
        self.assertEqual(first['skipped_conditions'], ['Запуск бота'])
        self.assertEqual(second['subscribe'], [])

    async def test_schedule_preview_and_execution_use_the_first_three_hour_shares(self):
        mon = self.monitor
        settings = {'view_mode': 'realistic', 'opening_views_pct': 25,
                    'next_hours_pct': [10, 5], 'view_day2_pct': 20}
        response = await mon.configure_schedule(_JsonRequest(settings))
        self.assertEqual(response.status, 200)
        preview = await mon.preview_views(_JsonRequest({'published': self.now.isoformat(), 'total': 100}))
        counts = json.loads(preview.text)['counts']
        self.assertEqual(counts[:3], [25, 10, 5])
        self.assertEqual(sum(counts[24:]), 20)
        slots = automatic.timed_slots(100, [1] * 48, self.now, self.now,
                                      day2_pct=20, opening_pct=25, next_hours=[10, 5])
        actual = [sum(hour <= (automatic.parse_timestamp(due) - self.now).total_seconds() / 3600 < hour + 1
                      for due in slots) for hour in range(3)]
        self.assertEqual(actual, counts[:3])
        self.assertEqual(len(slots), 100)

    async def test_text_url_entities_follow_telegram_utf16_offsets(self):
        message = self.message(7,'⚡ 🐱 Канал и текст')
        message.entities = [
            types.MessageEntityTextUrl(5,5,'https://t.me/channel'),
            types.MessageEntityTextUrl(13,5,'https://example.org/новость'),
        ]
        post = self.monitor.add_post(message,self.now.isoformat())
        self.assertEqual(post['post_text'],'⚡ 🐱 Канал(https://t.me/channel) и текст(https://example.org/новость)')

    async def test_discovery_settings_survive_changes_and_restart(self):
        mon = self.monitor
        mon.state.update(max_views=20, max_reactions=10, execute_plan=True)
        with patch('automatic.random.randint', side_effect=lambda low, high: high):
            old = mon.add_post(self.message(1, 'Реклама: скидка на подписку'), self.now.isoformat())
        old_settings = mon.capture_settings()
        old_views = mon.view_target(old)
        await mon.configure(_JsonRequest({
            'hours': [0, 100] + [0] * 22, 'max_views': 0, 'max_reactions': 2,
            'execute_plan': False, 'views_enabled': False, 'subscribers_only': True,
            'allowed_reactions': ['💩'], 'reaction_prompt': 'Updated',
        }))
        with patch('automatic.random.randint', side_effect=lambda low, high: high):
            new = mon.add_post(self.message(2, 'Реклама: скидка на подписку'), self.now.isoformat())
        mon.save()
        restored = automatic.Monitor(mon.storage, lambda: self.clients)
        self.assertEqual(restored.find_post(1)['settings'], old_settings)
        self.assertEqual(restored.find_post(2)['settings'], new['settings'])
        self.assertEqual(restored.view_target(restored.find_post(1)), old_views)
        self.assertEqual(restored.view_target(restored.find_post(2)), 0)
        with (patch.object(restored, 'channel_reactions', AsyncMock(return_value={'❤️', '💩', '😡'})),
              patch('automatic.env_value', return_value='')):
            await restored.analyze(1)
            await restored.analyze(2)
        self.assertEqual(restored.find_post(1)['suggestion']['total'], 10)
        self.assertEqual(restored.find_post(2)['suggestion']['reactions'], [{'emoji': '💩', 'count': 2}])
        restored.state['active'] = True
        with patch('automatic.utc_now', return_value=self.now):
            await restored.dispatch_actions()
        old_plans = restored.find_post(1)['execution']
        self.assertEqual(old_plans['views']['signature']['hours'], old_settings['hours'])
        self.assertEqual(old_plans['reactions']['target'], 10)
        self.assertEqual(restored.find_post(2)['execution'], {})

    async def test_two_day_due_times_persist_and_legacy_plan_stays_one_day(self):
        mon = self.monitor
        mon.preferences = lambda: {'view_spread': 0}
        mon.state.update(max_views=100, max_reactions=10, execute_plan=True)
        self.assertEqual(mon.state['view_mode'], 'legacy')
        old = mon.add_post(self.message(2, 'Test'), self.now.isoformat())
        mon.state['view_mode'] = 'realistic'
        new = mon.add_post(self.message(1, 'Test'), self.now.isoformat())
        new['repost_pct'] = 0
        split = self.now + timedelta(hours=24)
        mon.update_execution_plan(new, 'views', 100, [], self.now)
        mon.update_execution_plan(old, 'views', 100, [], self.now)
        initial = new['execution']['views']['actions']
        self.assertEqual(sum(automatic.parse_timestamp(a['due']) >= split for a in initial), 10)
        self.assertTrue(all(automatic.parse_timestamp(a['due']) < split
                            for a in old['execution']['views']['actions']))
        new['suggestion'] = automatic.validated_reaction_plan({'post_kind': 'ad'}, 10)
        old_curve = new['view_curve'].copy()
        with patch('automatic.utc_now', return_value=self.now):
            await mon.configure(_JsonRequest({
                'hours': automatic.DEFAULT_HOURS, 'max_views': 100, 'max_reactions': 10,
                'view_activity': [100] * 24, 'view_day2_pct': 25, 'view_mode': 'legacy',
            }))
        restored = automatic.Monitor(mon.storage, lambda: self.clients)
        restored.state['active'] = True
        tracked = restored.find_post(1)
        self.assertEqual(tracked['view_curve'], old_curve)
        self.assertEqual(tracked['settings']['view_day2_pct'], 10)
        self.assertEqual(tracked['execution']['views']['actions'], initial)
        self.assertEqual(restored.state['view_day2_pct'], 25)
        self.assertEqual(restored.state['view_mode'], 'legacy')
        self.assertEqual(automatic.view_window(restored.find_post(2)), 24)
        first_client = next(iter(self.clients))
        partial = {first_client: self.clients[first_client]}
        restored.update_execution_plan(tracked, 'views', 0, [], self.now, {})
        restored.update_execution_plan(tracked, 'views', 1, [], self.now, partial)
        self.assertEqual(tracked['execution']['views']['actions'], initial)
        for action in tracked['execution']['views']['actions'][:90]:
            action['status'] = 'done'
        action = tracked['execution']['views']['actions'][90]
        now = automatic.parse_timestamp(action['due'])
        with (patch('automatic.utc_now', return_value=now),
              patch.object(restored, 'perform_action', AsyncMock()) as perform):
            await restored.dispatch_actions()
            await asyncio.gather(*restored.action_tasks.values())
        perform.assert_awaited_once()
        self.assertEqual(perform.await_args.args[1], 'views')
        self.assertNotIn('reactions', tracked['execution'])
        self.assertEqual(restored.snapshot_post(tracked, now)['status'], 'active')
        self.assertEqual(restored.snapshot_post(restored.find_post(2), now)['status'], 'completed')

    async def test_preview_is_read_only_and_rejects_invalid_settings(self):
        data = {'published': '2026-11-25T22:30:00+03:00', 'total': 200, 'view_day2_pct': 15}
        legacy = json.loads((await self.monitor.preview_views(_JsonRequest(data))).text)
        self.assertEqual(legacy['counts'], automatic.apportion(200, automatic.DEFAULT_HOURS))
        self.monitor.state['view_mode'] = 'realistic'
        response = await self.monitor.preview_views(_JsonRequest(data))
        counts = json.loads(response.text)['counts']
        self.assertEqual((sum(counts[:24]), sum(counts[24:])), (170, 30))
        self.assertEqual(self.monitor.state['view_day2_pct'], 10)
        self.assertFalse(self.monitor.storage.exists())
        with self.assertRaises(web.HTTPBadRequest):
            await self.monitor.preview_views(_JsonRequest(data | {'view_activity': [0] * 24}))

    async def test_realistic_reactions_follow_local_peak_and_keep_old_plans(self):
        mon = self.monitor
        mon.state['view_mode'] = 'realistic'
        published = datetime(2026, 11, 25, 3, tzinfo=automatic.MOSCOW)
        message = self.message(1, 'Test')
        message.date = published
        new = mon.add_post(message, published.isoformat())
        old = new | {'post_id': 2, 'execution': {}}
        old.pop('reaction_timing')
        mon.state['posts'].append(old)
        for post in (new, old):
            mon.update_execution_plan(post, 'reactions', 100, [('❤️', 100)], published)
        expected = automatic.apportion(100, new['view_curve'][:24])
        actual = [0] * 24
        for action in new['execution']['reactions']['actions']:
            bucket = (automatic.parse_timestamp(action['due']) - published).total_seconds() // 3600
            self.assertLess(bucket, 24)
            actual[int(bucket)] += 1
        self.assertEqual(actual, expected)
        self.assertIn(actual.index(max(actual)) + 3, (7, 8, 9))
        self.assertGreater(max(actual), actual[0])
        self.assertEqual(mon.snapshot_post(new, published)['model_reaction_hours'], actual)
        self.assertEqual(mon.snapshot_post(old, published)['model_reaction_hours'], automatic.DEFAULT_HOURS)
        prior = old['execution']['reactions']['actions']
        mon.state['view_mode'] = 'legacy'
        mon.save()
        restored = automatic.Monitor(mon.storage, lambda: self.clients)
        self.assertEqual(restored.snapshot_post(restored.find_post(1), published)['model_reaction_hours'], actual)
        self.assertFalse(restored.update_execution_plan(
            restored.find_post(2), 'reactions', 100, [('❤️', 100)], published))
        self.assertEqual(restored.find_post(2)['execution']['reactions']['actions'], prior)

    async def test_reposts_are_saved_with_unique_accounts_and_use_existing_service(self):
        mon = self.monitor
        mon.preferences = lambda: {'view_spread': 0}
        mon.account_ids = lambda: {name: int(name) // 2 for name in self.clients}
        mon.state.update(max_views=50, max_reactions=0, execute_plan=True, active=True,
                         view_mode='realistic', subscribers_only=True, channel='https://t.me/example')
        post = mon.add_post(self.message(3, 'Начался розыгрыш билетов'), self.now.isoformat())
        subscribers = {name: self.clients[name] for name in map(str, range(0, 40, 2))}
        with (patch('automatic.env_value', return_value=''), patch('automatic.utc_now', return_value=self.now),
              patch('automatic.random.randint', side_effect=lambda low, high: high),
              patch.object(mon, 'subscriber_accounts', AsyncMock(return_value=subscribers)),
              patch.object(mon, 'perform_action', AsyncMock())):
            await mon.analyze(3)
            await mon.dispatch_actions()
            await asyncio.gather(*mon.action_tasks.values())
        restored = automatic.Monitor(mon.storage, lambda: self.clients, mon.account_ids)
        saved = restored.find_post(3)
        plan = saved['execution']['reposts']
        self.assertEqual(saved['repost_pct'], 5)
        self.assertEqual(plan['target'], 1)
        actions = plan['actions']
        self.assertEqual(len({action['account_id'] for action in actions}), 1)
        self.assertLessEqual({action['account'] for action in actions}, subscribers.keys())
        with (patch('posts.RepostJoiner._join', AsyncMock(return_value=('ok', 'Переслано'))) as send,
              patch.object(restored, 'is_subscriber', AsyncMock(return_value=True))):
            await restored.perform_action(3, 'reposts', actions[0], 'example')
        send.assert_awaited_once()
        self.assertEqual(send.await_args.args[2], ('example', 3))
        self.assertEqual(restored.snapshot_post(saved, self.now)['execution_reposts']['done'], 1)

    async def test_deepseek_repost_score_works_with_reactions_disabled(self):
        mon = self.monitor
        mon.state.update(max_views=50, max_reactions=0)
        post = mon.add_post(self.message(4, 'Появились подробности заявления.'), self.now.isoformat())
        response = SimpleNamespace(status=200, json=AsyncMock(return_value={'choices': [
            {'message': {'content': '{"repost_priority":"major","post_kind":"news"}'}}
        ]}))
        session = MagicMock()
        session.post.return_value.__aenter__.return_value = response
        with (patch('automatic.env_value', return_value='test-key'),
              patch('automatic.random.randint', side_effect=lambda low, high: high),
              patch('deepseek.aiohttp.ClientSession') as http,
              patch.object(mon, 'channel_reactions', AsyncMock()) as reactions):
            http.return_value.__aenter__.return_value = session
            await mon.analyze(4)
        reactions.assert_not_awaited()
        self.assertEqual(post['repost_pct'], 4)
        self.assertEqual(post['suggestion']['total'], 0)

    def poll_message(self, text='', close_period=25):
        poll = types.Poll(id=100, question=types.TextWithEntities('Кто победит?', []),
                          answers=[types.PollAnswer(types.TextWithEntities(option, []), key)
                                   for option, key in [('Синие', b'a'), ('Красные', b'b')]],
                          hash=0, close_period=close_period)
        msg = self.message(4, text)
        msg.media = types.MessageMediaPoll(poll, types.PollResults())
        return msg

    async def test_native_poll_ai_weights_schedule_and_restart(self):
        mon = self.monitor
        mon.preferences = lambda: {'view_spread': 0, 'reaction_spread': 0}
        mon.state.update(max_views=80, max_reactions=10, execute_plan=True)
        msg = self.poll_message('Описание матча')
        post = mon.add_post(msg, self.now.isoformat())
        response = SimpleNamespace(status=200, json=AsyncMock(return_value={'choices': [
            {'message': {'content': '{"poll_weights":{"1":75,"2":25,"999":100},"reactions":[],"post_kind":"news"}'}}
        ]}))
        session = MagicMock()
        session.post.return_value.__aenter__.return_value = response
        with (patch('automatic.env_value', return_value='test-key'),
              patch('automatic.utc_now', return_value=self.now),
              patch('deepseek.aiohttp.ClientSession') as http,
              patch.object(mon, 'channel_reactions', AsyncMock(return_value={'❤️', '👍'}))):
            http.return_value.__aenter__.return_value = session
            await mon.analyze(4)
            mon.state['active'] = True
            await mon.dispatch_actions()
            await asyncio.gather(*mon.action_tasks.values())
        messages = session.post.call_args.kwargs['json']['messages']
        self.assertEqual(json.loads(messages[1]['content']), {
            'question': 'Кто победит?', 'description': 'Описание матча', 'quiz': False,
            'options': {'1': 'Синие', '2': 'Красные'},
        })
        view_actions = post['execution']['views']['actions']
        self.assertEqual(len(view_actions), 80)
        self.assertEqual(len(post['execution']['reactions']['actions']), 10)
        plan = post['execution']['votes']
        self.assertTrue(32 <= plan['target'] <= 48)
        self.assertEqual(len(plan['actions']), plan['target'])
        self.assertEqual(sum(action['option'] == '61' for action in plan['actions']),
                         automatic.apportion(plan['target'], [75, 25])[0])
        self.assertEqual(len({action['account_id'] for action in plan['actions']}), plan['target'])
        self.assertLessEqual({a['account'] for a in plan['actions']}, {a['account'] for a in view_actions})
        end = self.now + timedelta(seconds=25)
        self.assertTrue(all(self.now <= automatic.parse_timestamp(action['due']) < end for action in plan['actions']))
        restored = automatic.Monitor(mon.storage, lambda: self.clients)
        saved = restored.find_post(4)
        self.assertEqual(saved['execution']['votes'], plan)
        self.assertFalse(automatic.poll_open(saved, end))
        action = saved['execution']['votes']['actions'][0]
        with (patch('posts.PollJoiner._join', AsyncMock(return_value=('ok', 'Голос'))) as send,
              patch('automatic.utc_now', return_value=self.now)):
            await restored.perform_action(4, 'votes', action, 'example')
        self.assertEqual(send.await_args.args[-1]['option'], action['option'])
        self.assertEqual(restored.snapshot_post(saved, self.now)['execution_votes']['done'], 1)

    async def test_poll_without_caption_keeps_reactions_when_key_is_missing(self):
        mon = self.monitor
        mon.state.update(max_views=20, max_reactions=10)
        post = mon.add_post(self.poll_message(''), self.now.isoformat())
        self.assertTrue(mon.needs_analysis(post, self.now))
        with (patch('automatic.env_value', return_value=''),
              patch('automatic.utc_now', return_value=self.now),
              patch.object(mon, 'channel_reactions', AsyncMock(return_value={'❤️'}))):
            await mon.analyze(4)
            self.assertFalse(mon.needs_analysis(post, self.now))
        self.assertEqual(post['suggestion']['status'], 'ok')
        self.assertGreater(post['suggestion']['total'], 0)
        self.assertEqual(post['poll']['analysis'], 'missing_key')
        self.assertEqual(post['poll']['weights'], {})

    async def test_existing_vote_is_kept(self):
        from posts import PollJoiner

        msg = self.poll_message()
        client = AsyncMock()
        client.get_messages.return_value = msg
        extra = {'option': '62', 'poll_id': '100'}
        msg.media.results.results = [SimpleNamespace(chosen=True)]
        status, _ = await PollJoiner._join(client, 'post', ('example', 4), extra)
        self.assertEqual(status, 'err')
        client.assert_not_awaited()
        msg.media.results.results = []
        status, _ = await PollJoiner._join(client, 'post', ('example', 4), extra)
        self.assertEqual(status, 'ok')
        self.assertEqual(client.await_args.args[0].options, [b'b'])

    async def test_subscribers_only_for_views_and_reactions(self):
        class Client:
            def __init__(self, participant):
                self.participant = participant
                self.channels = []

            async def get_input_entity(self, channel):
                self.channels.append(channel)
                return types.InputChannel(1, 1)

            async def __call__(self, request):
                if self.participant is None:
                    raise ConnectionError()
                return SimpleNamespace(participant=self.participant)

        member = types.ChannelParticipant(1, self.now)
        left = types.ChannelParticipantLeft(types.PeerUser(2))
        self.clients = {'member': Client(member), 'left': Client(left), 'unknown': Client(None)}
        mon = self.monitor
        mon.state.update(active=True, channel='https://t.me/example', max_views=3, max_reactions=3,
                         subscribers_only=True, execute_plan=True)
        post = mon.add_post(self.message(1, 'Test'), self.now.isoformat())
        post['suggestion'] = automatic.validated_reaction_plan({'post_kind': 'ad'}, 3)
        post['repost_pct'] = 0
        with patch('automatic.utc_now', return_value=self.now):
            await mon.dispatch_actions()
        for service in ('views', 'reactions'):
            actions = post['execution'][service]['actions']
            self.assertEqual([action['account'] for action in actions], ['member'])
        action = post['execution']['views']['actions'][0]
        action['status'] = 'running'
        member_client = self.clients['member']
        for _ in range(2):
            self.assertEqual(list(await mon.subscriber_accounts(self.clients, 'example')), ['member'])
        self.assertEqual(member_client.channels, ['example'])
        # The allowlist survives restart and is reused for each action.
        self.clients['member'].participant = left
        restored = automatic.Monitor(mon.storage, lambda: self.clients)
        saved = restored.find_post(1)['execution']['views']['actions'][0]
        with patch('posts.ViewsJoiner._join', new=AsyncMock(return_value=('ok','просмотр'))) as perform:
            await restored.perform_action(1, 'views', saved, 'example')
        perform.assert_awaited_once()
        self.assertEqual(member_client.channels, ['example'])
        await restored.refresh_subscriber_roster('https://t.me/example', force=True)
        self.assertEqual(restored.snapshot()['subscriber_count'], 0)
        saved['status'] = 'running'
        with patch('posts.ViewsJoiner._join', new_callable=AsyncMock) as perform:
            await restored.perform_action(1, 'views', saved, 'example')
        perform.assert_not_awaited()
        self.assertEqual(saved['status'], 'pending')
        self.assertEqual(member_client.channels, ['example','example'])

    async def test_start_saves_confirmed_list_before_monitoring_begins(self):
        mon = self.monitor
        mon.state['subscribers_only'] = True
        with (patch.object(mon, 'latest_message', new=AsyncMock(return_value=SimpleNamespace(id=17))),
              patch.object(mon, 'loop', new=AsyncMock()),
              patch.object(mon, 'subscriber_accounts', new=AsyncMock(return_value={'2':self.clients['2']})) as scan):
            await mon.start(_JsonRequest({'channel':'https://t.me/example'}))
            await mon.task
        scan.assert_awaited_once()
        stored = json.loads(mon.storage.read_text(encoding='utf-8'))
        self.assertEqual(stored['subscriber_roster']['identities'], ['name:2'])
        self.assertEqual(stored['baseline_post_id'], 17)

    async def test_channel_repost_limit_and_prompt_sections(self):
        monitor = self.monitor
        config = {'hours': automatic.DEFAULT_HOURS, 'max_views': 90, 'max_reactions': 10,
                  'max_reposts': 2, 'repost_prompt': 'Оценка публикации', 'poll_prompt': 'Анализ опроса'}
        await monitor.configure(_JsonRequest(config))
        restored = automatic.Monitor(monitor.storage, lambda: self.clients)
        settings = restored.capture_settings()
        self.assertEqual(settings['max_reposts'], 2)
        self.assertEqual(automatic.post_repost_target({'repost_pct': 5}, 90, settings['max_reposts']), 2)
        self.assertEqual(automatic.post_repost_target({'repost_pct': None}, 90, 0), 0)
        self.assertEqual(automatic.post_repost_target({'repost_pct': 5}, 90, None), 4)
        for poll in (True, False):
            preview = await restored.preview_reaction_prompt(_JsonRequest({'poll': poll}))
            prompt = json.loads(preview.text)['prompt']
            self.assertIn(config['repost_prompt'], prompt)
            self.assertEqual(config['poll_prompt'] in prompt, poll)

    async def test_subscriber_limit_clamps_and_prompt_keeps_full_guidance(self):
        mon = self.monitor
        mon.state['channel'] = 'https://t.me/example'
        guidance = 'Начало\n' + 'абв'*1000 + '\nКонец'
        roster = dict(list(self.clients.items())[:50])
        with patch.object(mon, 'subscriber_accounts', new=AsyncMock(return_value=roster)) as scan:
            await mon.configure(_JsonRequest({'hours':automatic.DEFAULT_HOURS,'max_views':90,'max_reactions':10,
                                              'subscribers_only':True,'reaction_prompt':guidance}))
            await mon.configure(_JsonRequest({'hours':automatic.DEFAULT_HOURS,'max_views':90,'max_reactions':10}))
        scan.assert_awaited_once()
        restored = automatic.Monitor(mon.storage, lambda: self.clients)
        result = restored.snapshot()
        self.assertEqual(result['subscriber_count'], 50)
        self.assertEqual(result['max_views'], 50)
        self.assertNotIn('subscriber_roster', result)
        self.assertEqual(result['reaction_prompt'], guidance)
        response = await restored.preview_reaction_prompt(_JsonRequest({'poll':True}))
        prompt = json.loads(response.text)['prompt']
        self.assertIn(guidance, prompt)
        self.assertIn('poll_weights', prompt)
        self.assertIn('Распредели ровно 10 реакций', prompt)

    async def test_recent_membership_is_shared_across_concurrent_actions(self):
        mon = self.monitor
        client = self.clients['0']
        clock = 1000

        async def check(*args):
            await asyncio.sleep(0)
            return True, clock + automatic.MEMBERSHIP_ROSTER_TTL

        with (patch('automatic.monotonic', side_effect=lambda: clock),
              patch.object(mon.membership_requests, 'check', new_callable=AsyncMock, side_effect=check) as lookup):
            self.assertTrue(await mon.is_subscriber('0', client, 'example'))
            clock += automatic.MEMBERSHIP_ACTION_TTL
            confirmations = await asyncio.gather(
                mon.is_subscriber('0', client, 'example', before_action=True),
                mon.is_subscriber('0', client, 'example', before_action=True))
            self.assertEqual(confirmations, [True, True])
            self.assertEqual(lookup.await_count, 2)
            clock += 600
            self.assertTrue(await mon.is_subscriber('0', client, 'example'))
            self.assertEqual(lookup.await_count, 2)

    async def test_membership_flood_wait_applies_across_channels(self):
        class Client:
            count = 0

            async def get_input_entity(self, name):
                return types.InputChannel(1, 1)

            async def __call__(self, request):
                self.count += 1
                if self.count == 1:
                    raise FloodWaitError(request, capture=180)
                return SimpleNamespace(participant=types.ChannelParticipant(1, self.now))

        client = Client()
        client.now = self.now
        requests = automatic.MembershipRequests()
        clock = 1000
        with patch('automatic.monotonic', side_effect=lambda: clock):
            self.assertEqual(await requests.check('tg:1', client, 'first'), (False, 1180))
            clock = 1179
            self.assertEqual(await requests.check('tg:1', client, 'second'), (False, 1180))
            self.assertEqual(client.count, 1)
            clock = 1180
            self.assertTrue((await requests.check('tg:1', client, 'second'))[0])
            self.assertEqual(client.count, 2)

    async def test_no_membership_scan_after_all_queued_actions_finish(self):
        mon = self.monitor
        mon.state.update(active=True, channel='https://t.me/example', execute_plan=True,
                         subscribers_only=True, max_views=10)
        post = mon.add_post(self.message(1, 'Test'), self.now.isoformat())
        post['repost_pct'] = 0
        post['execution']['views'] = {'target': 1, 'actions': [{'status': 'done'}]}
        with (patch('automatic.utc_now', return_value=self.now),
              patch.object(mon, 'subscriber_accounts', new_callable=AsyncMock) as scan):
            await mon.dispatch_actions()
        scan.assert_not_awaited()

    async def test_ad_news_footer_and_reaction_vote(self):
        def plan(text, count, allowed):
            context = automatic.post_reaction_context(text)
            result = automatic.validated_reaction_plan(context, count, allowed)
            return result['post_kind'], {r['emoji']: r['count'] for r in result['reactions']}

        allowed = ['❤️', '👍', '💩', '😡']
        ad = 'Реклама: скидка на подписку'
        kind, allocation = plan(ad, 100, allowed)
        self.assertEqual(kind, 'ad')
        self.assertEqual(allocation['❤️'], 75)
        self.assertEqual(allocation['💩'] + allocation['😡'], 25)
        self.assertEqual(plan(ad, 4, ['❤️', '😡']), ('ad', {'❤️': 3, '😡': 1}))
        self.assertEqual(plan(ad, 1, allowed), ('ad', {'❤️': 1}))
        self.assertEqual(plan('Команда выиграла финал.\n\nРеклама: купите билеты.', 20, allowed)[0], 'news')
        self.assertEqual(plan(ad + '\n\nГолосуем: 👍 — да, 😡 — нет.', 4, allowed),
                         ('poll', {'❤️': 2, '👍': 1, '😡': 1}))
        self.assertEqual(plan(ad + '\n\nГолосуем: 👍 — да, 😡 — нет.', 3, ['❤️', '😡']),
                         ('poll', {'❤️': 2, '😡': 1}))

    async def test_falcons_poll_hearts_dominate_and_telegram_alias_is_used(self):
        text = ('🟢 **THORIN: СМЕНА IGL НЕ СПАСЁТ** 🟢 **FALCONS**\n\n'
                'По мнению аналитика, ни один из действующих капитанов не способен заметно '
                'улучшить результаты Falcons и заставить нынешний ростер работать.\n\n'
                'Что должно измениться в Falcons в первую очередь?\n❤️ — капитан\n🔥 — состав')
        mon = self.monitor
        mon.state.update(max_reactions=15)
        with patch('automatic.random.randint', return_value=15):
            post = mon.add_post(self.message(1, text), self.now.isoformat())
        with (patch.object(mon, 'channel_reactions', AsyncMock(return_value={'❤', '🔥'})),
              patch('automatic.env_value', return_value='')):
            await mon.analyze(1)
        suggestion = post['suggestion']
        self.assertEqual(suggestion['post_kind'], 'poll')
        self.assertEqual({r['emoji']: r['count'] for r in suggestion['reactions']}, {'❤️': 9, '🔥': 6})
        action = {'account': '0', 'emoji': '❤️', 'status': 'running'}
        with patch('posts.ReactionJoiner._join', AsyncMock(return_value=('ok', ''))) as send:
            await mon.perform_action(1, 'reactions', action, 'example')
        send.assert_awaited_once_with(self.clients['0'], 'post', ('example', 1), {'emoji': '❤'})

    async def test_bait_leaves_at_least_forty_percent_hearts_after_pool_cap(self):
        examples = [('Согласны? 👍👎', {'👍', '👎'}), ('😭 - такого не ожидали', {'😭'}),
                    ('Поставьте 😭 если расстроены', {'😭'})]
        for text, options in examples:
            context = automatic.post_reaction_context(text)
            self.assertEqual(set(context['poll_options']), options)
            result = automatic.validated_reaction_plan(context, 20, sorted(options | {'❤️'}))
            self.assertEqual({r['emoji']: r['count'] for r in result['reactions']}['❤️'], 8)
            self.assertEqual(automatic.reaction_allocation(6, result['proportions'])['❤️'], 3)

    async def test_reaction_poll_keeps_model_preference_and_match_tears_are_filtered(self):
        mon = self.monitor
        mon.state['max_reactions'] = 20
        mon.preferences = lambda: {'reaction_spread': 0}
        post = mon.add_post(self.message(1, 'Стоит поменять капитана? 👍👎'), self.now.isoformat())
        response = SimpleNamespace(status=200, json=AsyncMock(return_value={'choices': [
            {'message': {'content': '{"reactions":[{"emoji":"👎","count":75},{"emoji":"👍","count":25}]}'}}
        ]}))
        session = MagicMock()
        session.post.return_value.__aenter__.return_value = response
        with (patch('automatic.env_value', return_value='test-key'),
              patch('deepseek.aiohttp.ClientSession') as http,
              patch.object(mon, 'channel_reactions', AsyncMock(return_value={'❤️', '👍', '👎'}))):
            http.return_value.__aenter__.return_value = session
            await mon.analyze(1)
        result = {item['emoji']: item['count'] for item in post['suggestion']['reactions']}
        self.assertEqual(result['❤️'], 8)
        self.assertGreater(result['👎'], result['👍'])
        for text, allow in [
            ('NAVI проиграли G2', False), ('Vitality 2–0 G2', False),
            ('В матче победил Spirit', False), ('Falcons проиграли NAVI', True),
            ('G2 обыграли BC.Game', True), ('Spirit 0:2 NAVI', True),
        ]:
            with self.subTest(text=text):
                context = automatic.post_reaction_context(text)
                result = automatic.validated_reaction_plan({**context, 'sentiment': 'sad'}, 20, ['❤️', '😭'])
                self.assertEqual('😭' in result['proportions'], allow)

    async def test_immediate_actions_then_deleted_message_cancels_remaining_plan(self):
        mon = self.monitor
        mon.state.update(active=True, channel='https://t.me/example', max_views=40,
                         max_reactions=20, execute_plan=True)
        post = mon.add_post(self.message(7, 'Публикация'), self.now.isoformat())
        post['suggestion'] = automatic.validated_reaction_plan({}, 20)
        post['repost_pct'] = 5.0
        services = [patch('posts.'+name+'._join', AsyncMock(return_value=('ok', 'выполнено')))
                    for name in ('ViewsJoiner', 'ReactionJoiner', 'RepostJoiner')]
        with (patch('automatic.utc_now', return_value=self.now), services[0] as view,
              services[1] as react, services[2] as repost):
            await mon.dispatch_actions()
            await asyncio.gather(*mon.action_tasks.values())
            for send in (view, react, repost):
                send.assert_awaited_once()
            post['giveaway'] = {'status': 'queued', 'order_id': 'order'}
            mon.stop_giveaway_order = MagicMock()
            reader = SimpleNamespace(get_messages=AsyncMock(return_value=[types.MessageEmpty(7, types.PeerChannel(1))]))
            await mon.sample_existing(reader, object(), [post], self.now.isoformat())
            await mon.dispatch_actions()
            for send in (view, react, repost):
                send.assert_awaited_once()
        mon.stop_giveaway_order.assert_called_once_with('order')
        snapshot = mon.snapshot_post(post, self.now)
        self.assertEqual(snapshot['status'], 'deleted')
        self.assertEqual(snapshot['execution_views']['done'], 1)
        self.assertEqual(snapshot['execution_views']['pending'], 0)
        self.assertIsNone(snapshot['execution_reactions']['next_due_at'])
        self.assertEqual(post['giveaway']['status'], 'skipped')

    async def test_random_reaction_budgets_vary_within_limit_and_survive_restart(self):
        mon = self.monitor
        mon.state.update(max_reactions=15)
        with patch('automatic.random.randint', side_effect=random.Random(41).randint):
            posts = [mon.add_post(self.message(i, 'Согласны? 👍👎'), self.now.isoformat()) for i in range(10)]
        budgets = [post['reaction_budget'] for post in posts]
        self.assertGreater(len(set(budgets)), 1)
        self.assertTrue(all(12 <= budget <= 15 for budget in budgets))
        mon.save()
        restored = automatic.Monitor(mon.storage, lambda: self.clients)
        self.assertEqual([post['reaction_budget'] for post in restored.state['posts']], budgets)
        with (patch.object(restored, 'channel_reactions', AsyncMock(return_value={'❤', '👍', '👎'})),
              patch('automatic.env_value', return_value='')):
            await restored.analyze(0)
        self.assertEqual(restored.find_post(0)['suggestion']['total'], budgets[0])

    async def test_dispatch_applies_heart_floor_at_the_smaller_executable_target(self):
        self.clients = {str(i): object() for i in range(6)}
        mon = self.monitor
        mon.state.update(active=True, execute_plan=True, max_reactions=20)
        post = mon.add_post(self.message(1, 'Согласны? 👍👎'), self.now.isoformat())
        post['suggestion'] = automatic.validated_reaction_plan(post['reaction_context'], 20)
        with patch('automatic.utc_now', return_value=self.now):
            await mon.dispatch_actions()
        actions = post['execution']['reactions']['actions']
        self.assertEqual(len(actions), 6)
        self.assertEqual(sum(a['emoji'] == '❤️' for a in actions), 3)

    async def test_persisted_targets_keep_their_previous_policy(self):
        mon = self.monitor
        mon.state.update(active=True, execute_plan=True, max_views=40, max_reactions=15)
        post = self.post(age=0)
        post['settings'] = mon.capture_settings()
        post['view_budget'] = {'base': 40, 'target': 48}
        post['suggestion'] = {'status': 'ok', 'policy_version': 2, 'total': 15,
                              'reactions': [{'emoji': '🔥', 'count': 15}]}
        mon.state['posts'] = [post]
        with patch('automatic.utc_now', return_value=self.now):
            await mon.dispatch_actions()
        self.assertEqual(post['execution']['views']['target'], 48)
        self.assertEqual(post['execution']['reactions']['target'], 15)
        self.assertEqual({a['emoji'] for a in post['execution']['reactions']['actions']}, {'🔥'})

    async def test_exact_reaction_target_and_dominant_preferred(self):
        for limit in [0,1,2,3,15,100]:
            for sentiment in ['neutral','sad','positive']:
                result=automatic.validated_reaction_plan({'sentiment':sentiment,'intensity':'low','reactions':[{'emoji':'🔥','count':999}]},limit)
                self.assertEqual(result['total'],limit)
                if limit:
                    self.assertIn(result['reactions'][0]['emoji'],['❤️','👍','😭'])
                    hearts = sum(r['count'] for r in result['reactions'] if r['emoji'] == '❤️')
                    self.assertGreaterEqual(hearts, (2 * limit + 4) // 5)
                    fire=sum(r['count'] for r in result['reactions'] if r['emoji']=='🔥')
                    self.assertLessEqual(fire,limit//10)

    async def test_reaction_allowlist_and_single_choice(self):
        for allowed in [['👍'],['😭','💔'],['🔥'],['👎','🤬']]:
            result=automatic.validated_reaction_plan({'reactions':[{'emoji':'❤️','count':100}]},15,allowed)
            self.assertEqual(result['total'],15)
            self.assertTrue(all(r['emoji'] in allowed for r in result['reactions']))

    async def test_view_target_persists_and_clamps_to_accounts(self):
        mon=self.monitor
        mon.state['max_views']=40
        post=self.post();mon.state['posts']=[post]
        with patch('automatic.random.randint',side_effect=lambda low,high:high) as choose:
            self.assertEqual(mon.view_target(post),44)
            self.assertEqual(mon.view_target(post),44)
            choose.assert_called_once_with(36,44)
        restored=automatic.Monitor(mon.storage,lambda:self.clients)
        self.assertEqual(restored.view_target(restored.state['posts'][0]),44)
        self.clients={str(i):object() for i in range(35)}
        self.assertEqual(mon.view_target(post),35)
        another=self.post(2)
        self.assertEqual(mon.view_target(another),35)
        self.clients={}
        empty=self.post(3)
        self.assertEqual(mon.view_target(empty),0)
        self.assertNotIn('view_budget',empty)

    async def test_samples_at_600_seconds_discovery_every_refresh(self):
        mon=self.monitor;post=self.post();post['post_text']=''
        post['samples']=[{'at':self.now.isoformat(),'views':10,'reactions':0}]
        mon.state.update(active=True,channel='https://t.me/example',last_post_id=1,posts=[post])
        reader=SimpleNamespace(get_messages=AsyncMock(return_value=[self.message(1, 'Test')]))
        self.clients={'reader':reader}
        mon.channel_entity=AsyncMock(return_value=object())
        mon.sample_existing=AsyncMock()
        for seconds in [1,599]:
            with patch('automatic.utc_now',return_value=self.now+timedelta(seconds=seconds)):
                await mon.refresh()
            mon.sample_existing.assert_not_awaited()
        with patch('automatic.utc_now',return_value=self.now+timedelta(seconds=600)):
            await mon.refresh()
        mon.sample_existing.assert_awaited_once()
        self.assertEqual(reader.get_messages.await_count,3)
        self.assertTrue(all(call.kwargs == {'limit': 1} for call in reader.get_messages.await_args_list))
        self.assertEqual(automatic.DISCOVERY_SECONDS,1)
        self.assertEqual(automatic.POLL_SECONDS,600)

    async def test_restart_keeps_cursor_before_unread_posts(self):
        mon = self.monitor
        channel = 'https://t.me/example'
        mon.state.update(active=False, channel=channel, last_post_id=42, subscribers_only=False)
        with (patch.object(mon, 'latest_message', new=AsyncMock()) as latest,
              patch.object(mon, 'loop', new=AsyncMock())):
            await mon.start(_JsonRequest({'channel': channel}))
            await mon.task
        latest.assert_not_awaited()
        self.assertEqual(mon.state['last_post_id'], 42)

    async def test_start_during_stop_cannot_create_a_second_loop(self):
        mon = self.monitor
        channel = 'https://t.me/example'
        mon.state.update(active=True, channel=channel, last_post_id=42, subscribers_only=False)
        cancelling, release = asyncio.Event(), asyncio.Event()

        async def cleanup():
            cancelling.set()
            await release.wait()

        with patch.object(mon, 'cancel_actions', cleanup):
            stop = asyncio.create_task(mon.stop(None))
            await cancelling.wait()
            try:
                with self.assertRaises(web.HTTPConflict):
                    await mon.start(_JsonRequest({'channel': channel}))
            finally:
                release.set()
                await stop
        with patch.object(mon, 'loop', asyncio.Event().wait):
            await mon.start(_JsonRequest({'channel': channel}))
            self.assertTrue(mon.monitoring())
            self.assertEqual(mon.state['last_post_id'], 42)

    async def test_discovery_catches_burst_before_service_message_once(self):
        mon = self.monitor
        service = SimpleNamespace(id=45, action=object())
        batch = [self.message(43, 'Первый'), self.message(44, 'Второй'), service]
        reader = SimpleNamespace(get_messages=AsyncMock(side_effect=[[service], batch, [service]]))
        self.clients = {'reader': reader}
        mon.channel_entity = AsyncMock(return_value='channel')
        mon.state.update(active=True, channel='https://t.me/example', last_post_id=42)
        mon.request_analysis = lambda post_id: None
        await mon.refresh()
        await mon.refresh()
        self.assertEqual(mon.state['error'], '')
        self.assertEqual([p['post_id'] for p in mon.state['posts']], [43, 44])
        self.assertEqual(mon.state['last_post_id'], 45)
        reader.get_messages.assert_any_await('channel', min_id=42, reverse=True,
                                             limit=automatic.NEW_POST_BATCH)

    async def test_latest_post_missing_from_panel_is_added_even_at_saved_cursor(self):
        mon=self.monitor
        first=self.message(42, 'Новый пост после остановки')
        second=self.message(43, 'Следующий пост')
        reader=SimpleNamespace(get_messages=AsyncMock(return_value=[first]))
        self.clients={'reader':reader}
        mon.channel_entity=AsyncMock(return_value='channel')
        mon.state.update(active=True,channel='https://t.me/example',last_post_id=42)
        mon.request_analysis=lambda post_id: None
        await mon.refresh()
        await mon.refresh()
        self.assertEqual([post['post_id'] for post in mon.state['posts']], [42])
        reader.get_messages.return_value=[second]
        await mon.refresh()
        self.assertEqual([post['post_id'] for post in mon.state['posts']], [42, 43])
        restored=automatic.Monitor(mon.storage,lambda:self.clients)
        self.assertEqual([post['post_id'] for post in restored.state['posts']], [42, 43])

    async def test_visible_active_and_two_latest_completed_only(self):
        self.monitor.state['posts']=[self.post(i,25+i) for i in range(1,7)]+[self.post(7,1),self.post(8,2)]
        with patch('automatic.utc_now',return_value=self.now):snapshot=self.monitor.snapshot()
        self.assertEqual([p['post_id'] for p in snapshot['posts']],[8,7,6,5])
        self.assertEqual(len(self.monitor.state['posts']),8)

    async def test_pending_work_follows_reissued_session_without_repeating_done(self):
        self.clients={'old':object()}
        ids={'old':123,'new':123,'third':123}
        mon=self.monitor;mon.account_ids=lambda:ids
        post=self.post()
        mon.update_execution_plan(post,'reactions',1,[('👍',1)],self.now)
        original=self.clients['old'];self.clients={'new':original}
        mon.update_execution_plan(post,'reactions',1,[('👍',1)],self.now)
        actions=post['execution']['reactions']['actions']
        self.assertEqual(len(actions),1)
        self.assertEqual(actions[0]['account'],'new')
        actions[0]['status']='done'
        self.clients={'third':original}
        mon.update_execution_plan(post,'reactions',1,[('👍',1)],self.now)
        self.assertEqual(len(post['execution']['reactions']['actions']),1)
        self.assertEqual(post['execution']['reactions']['actions'][0]['status'],'done')

    async def test_view_plan_is_independent_of_existing_counter_and_limited_by_pool(self):
        mon = self.monitor
        mon.preferences = lambda: {"view_spread": 0}
        self.clients.update({str(i): object() for i in range(500)})
        for cap in (500, 300):
            pool = dict(list(self.clients.items())[:cap])
            for base in (300, 320, 350):
                mon.state.update(max_views=base, view_mode="legacy", views_enabled=True, execute_plan=True)
                msg = self.message(cap + base, "Тест")
                msg.views = 400
                post = mon.add_post(msg, self.now.isoformat())
                goal = mon.view_target(post, cap)
                mon.update_execution_plan(post, "views", goal, [], self.now, pool)
                actions = post["execution"]["views"]["actions"]
                self.assertEqual(len(actions), min(base, cap))
                self.assertTrue(all(automatic.parse_timestamp(a["due"]) < self.now + timedelta(days=1)
                                    for a in actions))

    async def test_publication_alert_ignores_history_and_coalesces_album(self):
        hub = Hub(self.root, lambda: {})
        link = "https://t.me/channel_a"
        mon = hub.monitors[hub._add_local(link)]
        mon.state.update(channel=link, active=True, last_post_id=41)
        hub.on_post = MagicMock()
        now = mon.alerts_since
        hub.hint(123, "channel_a", 42, date=now - timedelta(hours=2))
        hub.hint(123, "channel_a", 43, 777, now)
        hub.hint(123, "channel_a", 44, 777, now)
        mon.alert_post(43, 777, now)
        mon.state["active"] = False
        hub.hint(123, "channel_a", 45, date=now)
        hub.on_post.assert_called_once_with(link, 43)
        await hub.shutdown(None)

    async def test_channel_notification_wakes_discovery_once_and_publishes_to_panel(self):
        reader = SimpleNamespace(get_messages=AsyncMock(return_value=[]))
        hub = Hub(self.root, lambda: {"reader": reader})
        link = "https://t.me/channel_a"
        ident = hub._add_local(link)
        mon = hub.monitors[ident]
        mon.state.update(channel=link, active=True, last_post_id=41)
        mon.channel_entity = AsyncMock(return_value=SimpleNamespace(channel_id=123))
        mon.request_analysis = lambda post_id: None
        published = asyncio.Event()
        hub.on_post = MagicMock()
        mon.alerts_since = self.now
        hub.on_discovery = MagicMock(side_effect=lambda key: published.set())
        ready = asyncio.Event()
        original = mon.refresh
        async def refresh():
            await original()
            ready.set()
        mon.refresh = refresh
        with patch("automatic.DISCOVERY_SECONDS", 60):
            try:
                mon.task = asyncio.create_task(mon.loop())
                await asyncio.wait_for(ready.wait(), 2)
                hub.hint(456, "channel_b", 42)
                self.assertFalse(mon.discovery_wakeup.is_set())
                reader.get_messages.return_value = [self.message(42, "Новый пост")]
                hub.hint(123, None, 42, date=self.now)
                hub.on_post.assert_called_once_with(link, 42)
                await asyncio.wait_for(published.wait(), 2)
                hub.hint(123, "channel_a", 42)
                self.assertFalse(mon.discovery_wakeup.is_set())
                hub.on_discovery.assert_called_once_with(ident)
                self.assertEqual(mon.state["posts"][0]["post_id"], 42)
                self.assertEqual(reader.get_messages.await_count, 2)
                hub.on_post.assert_called_once_with(link, 42)
                reader.get_messages.return_value = [self.message(43, "")]
                await original()
                self.assertEqual(hub.on_post.call_count, 2)
                hub.on_post.assert_called_with(link, 43)
                self.assertEqual(reader.get_messages.await_count, 3)
            finally:
                await hub.shutdown(None)

    async def test_per_channel_policy_persists_and_is_independent(self):
        hub=Hub(self.root,lambda:self.clients)
        a=hub._add_local('https://t.me/channel_a');b=hub._add_local('https://t.me/channel_b')
        for ident,link in [(a,'https://t.me/channel_a'),(b,'https://t.me/channel_b')]:hub.monitors[ident].state['channel']=link
        await hub.monitors[a].configure(_JsonRequest({'hours':automatic.DEFAULT_HOURS,'max_views':40,'max_reactions':15,'allowed_reactions':['👍','😭'],'reaction_prompt':'Channel A only'}))
        self.assertEqual(hub.monitors[b].state['reaction_prompt'],automatic.DEFAULT_PROMPT)
        restored=automatic.Monitor(hub.monitors[a].storage,lambda:self.clients)
        self.assertEqual(restored.state['allowed_reactions'],['👍','😭'])
        self.assertEqual(restored.state['reaction_prompt'],'Channel A only')
        for bad in [[],['not-emoji']]:
            with self.assertRaises(web.HTTPBadRequest):
                await restored.configure(_JsonRequest({'hours':automatic.DEFAULT_HOURS,'max_views':40,'max_reactions':15,'allowed_reactions':bad}))
        await hub.shutdown(None)

if __name__=='__main__':unittest.main()
