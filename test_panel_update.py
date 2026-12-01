import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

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
