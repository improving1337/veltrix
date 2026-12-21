import asyncio
import io
import logging
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

import panel_runtime


class PanelRuntimeTests(unittest.IsolatedAsyncioTestCase):
    def test_second_launch_refused_and_restart_allowed(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            with panel_runtime.single_instance(root):
                with self.assertRaises(RuntimeError):
                    with panel_runtime.single_instance(root):
                        self.fail("duplicate instance")
            with panel_runtime.single_instance(root):
                pass

    async def test_console_burst_and_http(self):
        stream = io.StringIO()
        handler = logging.StreamHandler(stream)
        app = web.Application()
        app.cleanup_ctx.append(panel_runtime.diagnostics)

        async def health(request):
            return web.Response(text="ok")

        app.router.add_get("/", health)
        log = logging.getLogger("telethon.network.mtprotosender")
        template = "Security error while unpacking a received message: %s"
        error = "Server replied with a wrong session ID (see FAQ for details)"

        async def burst():
            for i in range(10000):
                log.warning(template, error)
                if i % 100 == 0:
                    await asyncio.sleep(0)

        with patch.object(logging.getLogger(), "handlers", [handler]):
            async with TestClient(TestServer(app)) as client:
                task = asyncio.create_task(burst())
                try:
                    response = await asyncio.wait_for(client.get("/"), 2)
                    self.assertEqual(await response.text(), "ok")
                finally:
                    await task
                log.warning(template, "another security warning")
                log.error(template, error)
                handler.filters[0].report()
                log.warning(template, error)
            self.assertFalse(handler.filters)
        output = stream.getvalue()
        self.assertIn("another security warning", output)
        self.assertIn("объединено повторов: 9999", output)
        self.assertEqual(output.count(error), 3)

    async def test_delayed_loop_reports_lag_and_flushes(self):
        warnings = Mock(spec=panel_runtime.SessionWarnings)
        with patch("panel_runtime.asyncio") as runtime, patch("panel_runtime.logging.warning") as log:
            runtime.get_running_loop.return_value.time.side_effect = [0, 0, 11, 11]
            async def sleep(seconds):
                if log.called:
                    raise asyncio.CancelledError
            runtime.sleep = sleep
            with self.assertRaises(asyncio.CancelledError):
                await panel_runtime.monitor_loop(warnings)
            log.assert_called_once_with("[PANEL] Задержка цикла событий %.2f с", 10)
            warnings.report.assert_called_once_with()

    def test_watchdog_captures_stalled_thread_without_local_values(self):
        import threading
        secret = "private-local-value"
        captured = threading.Event()
        watchdog = panel_runtime.LoopWatchdog()
        watchdog.last_tick -= 3
        with patch("panel_runtime.logging.warning", side_effect=lambda *args: captured.set()) as log:
            watchdog.thread.start()
            try:
                self.assertTrue(captured.wait(2))
            finally:
                watchdog.stop.set()
                watchdog.thread.join(1)
            stack = log.call_args.args[-1]
            self.assertIn("test_panel_runtime.py:", stack)
            self.assertNotIn(secret, stack)
            self.assertNotIn(str(Path.cwd()), stack)
            self.assertFalse(watchdog.thread.is_alive())
