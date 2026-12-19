import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import panel_update


class PanelUpdateTests(unittest.TestCase):
    def make_fixture(self, directory):
        root = Path(directory)
        work = root / "security/update-fixture"
        stage = work / "stage"
        stage.mkdir(parents=True)
        for runtime in (".env", "Session/test.session", "security/data.sqlite"):
            path = root / runtime
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(b"keep")
        (root / "main.py").write_text("print('previous')\n")
        target = "a" * 40
        panel_update.save_json(work / "plan.json", {"git": False, "old": None, "target": target, "repository": "a/b"})
        (work / "apply.py").write_bytes(Path(panel_update.__file__).read_bytes())
        return root, work, stage, target

    def execute(self, root, work):
        return subprocess.run([sys.executable, str(work / "apply.py"), str(root), str(work)], cwd=root,
                              capture_output=True, timeout=10, check=True)

    def test_staged_import_uses_installed_dependency_paths_without_secrets_or_old_code(self):
        with tempfile.TemporaryDirectory() as directory:
            root, _, stage, _ = self.make_fixture(directory)
            external_packages = root / ".local"
            external_packages.mkdir()
            (external_packages / "fixture_dependency.py").write_text("value = 1")
            (root / "previous_only.py").write_text("raise RuntimeError('old code imported')")
            (stage / "requirements.txt").touch()
            (stage / "panel_update.py").touch()
            index = stage / "web/assets/classic/index.html"
            asset = index.parent / "assets/example.js"
            asset.parent.mkdir(parents=True)
            index.write_text('<script src="/assets/classic/assets/example.js"></script>')
            asset.touch()
            main = stage / "main.py"
            main.write_text("import os, importlib.util, fixture_dependency\n"
                            "assert fixture_dependency.value == 1\n"
                            "assert importlib.util.find_spec('previous_only') is None\n"
                            "assert 'GITHUB_UPDATE_TOKEN' not in os.environ\n"
                            "# panel_update.signal_ready(\n")
            with (patch.object(sys, "path", [str(root), str(external_packages), *sys.path]),
                  patch.dict(os.environ, {"GITHUB_UPDATE_TOKEN": "fixture"})):
                panel_update.validate_stage(stage, root)
            main.write_text("import veltrix_fixture_missing_dependency\n# panel_update.signal_ready(\n")
            with self.assertRaisesRegex(ValueError, "veltrix_fixture_missing_dependency"):
                panel_update.validate_stage(stage, root)

    def test_zip_confirms_new_version_and_leaves_runtime_files_intact(self):
        with tempfile.TemporaryDirectory() as directory:
            root, work, stage, target = self.make_fixture(directory)
            (stage / "main.py").write_text("import json, os, time\n"
                                          "from pathlib import Path\n"
                                          "version = json.loads(Path('.veltrix-version').read_text())['commit']\n"
                                          "Path(os.environ['VELTRIX_UPDATE_READY']).write_text(json.dumps({'commit':version,'pid':os.getpid()}))\n"
                                          "time.sleep(.6)\n")
            self.execute(root, work)
            self.assertEqual(panel_update.version(root), target)
            self.assertEqual(panel_update.read_json(root / panel_update.STATE)["phase"], "success")
            for path in (".env", "Session/test.session", "security/data.sqlite"):
                self.assertEqual((root / path).read_bytes(), b"keep")

    def test_bad_start_restores_code_and_restarts_previous_process(self):
        with tempfile.TemporaryDirectory() as directory:
            root, work, stage, _ = self.make_fixture(directory)
            (stage / "main.py").write_text("raise SystemExit(1)\n")
            (stage / "new.py").write_text("# new\n")
            result = self.execute(root, work)
            self.assertIn(b"previous", result.stdout)
            self.assertEqual((root / "main.py").read_text(), "print('previous')\n")
            self.assertFalse((root / "new.py").exists())
            self.assertIsNone(panel_update.version(root))
            self.assertEqual(panel_update.read_json(root / panel_update.STATE)["phase"], "error")

    def test_git_is_fast_forwarded_instead_of_replacing_the_checkout(self):
        with tempfile.TemporaryDirectory() as directory:
            root, work, _, _ = self.make_fixture(directory)
            panel_update.git(root, "init", "-q")
            panel_update.git(root, "config", "user.email", "fixture@example.org")
            panel_update.git(root, "config", "user.name", "Fixture")
            panel_update.git(root, "add", "main.py")
            panel_update.git(root, "commit", "-qm", "before")
            old = panel_update.version(root)
            (root / "main.py").write_text("import json, os, time, subprocess\n"
                                         "from pathlib import Path\n"
                                         "version = subprocess.check_output(['git', 'rev-parse', 'HEAD']).decode().strip()\n"
                                         "Path(os.environ['VELTRIX_UPDATE_READY']).write_text(json.dumps({'commit':version,'pid':os.getpid()}))\n"
                                         "time.sleep(.6)\n")
            panel_update.git(root, "commit", "-qam", "after")
            target = panel_update.version(root)
            panel_update.git(root, "reset", "--keep", old)
            panel_update.save_json(work / "plan.json", {"git": True, "old": old, "target": target, "repository": "a/b"})
            self.execute(root, work)
            self.assertEqual(panel_update.version(root), target)
            self.assertEqual((root / ".env").read_bytes(), b"keep")
            self.assertEqual(panel_update.read_json(root / panel_update.STATE)["phase"], "success")


class TelegramUpdateTests(unittest.IsolatedAsyncioTestCase):
    async def test_bot_uses_saved_repository_and_shared_update_lock(self):
        import asyncio
        import json
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            stop = asyncio.Event()
            updater = panel_update.PanelUpdate(root, stop)
            target = "a" * 40
            source = {"repository": "https://github.com/example/panel"}
            with (patch("panel_update.github", return_value=json.dumps({"sha": target})) as fetch,
                  patch("panel_update.prepare") as stage, patch("automatic.env_value", return_value="")):
                _, status = await updater.run_update(source, "check")
                self.assertEqual(status, 200)
                _, status = await updater.run_update({**source, "commit": "b"*40}, "install")
                self.assertEqual(status, 400)
                stage.assert_not_called()
                updater.current = target
                self.assertFalse((await updater.update_from_bot())["available"])
                self.assertFalse(stop.is_set())
                updater.current = None
                self.assertTrue((await updater.update_from_bot())["restarting"])
                fetch.assert_called_with("repos/example/panel/commits/main", "")
                stage.assert_called_once_with(root, updater.work, "example/panel", target, "")
                self.assertTrue((await updater.update_from_bot())["busy"])
                await asyncio.wait_for(stop.wait(), 2)
