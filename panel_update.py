"""Install a verified GitHub main version after the running panel has shut down."""
import asyncio
import base64
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath

VERSION = ".veltrix-version"
STATE = "security/update.json"
HANDOFF = "security/update-handoff.json"
MAX_ARCHIVE = 100 * 1024 * 1024
RELEASE_SHA = re.compile(r"[0-9a-f]{40}")
REPO_URL = re.compile(r"https://github\.com/([A-Za-z0-9][A-Za-z0-9-]*)/([A-Za-z0-9_.-]+?)(?:\.git)?/?")


def read_json(path):
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def save_json(path, value):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            json.dump(value, file, ensure_ascii=False)
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def repository(value):
    match = REPO_URL.fullmatch(value.strip()) if isinstance(value, str) else None
    if not match or match[2] in {".", ".."}:
        raise ValueError("Укажите ссылку https://github.com/владелец/репозиторий")
    return "/".join(match.groups())


class GitHubRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        from urllib.parse import urlsplit
        target = urlsplit(newurl)
        if target.scheme != "https" or target.netloc not in {"api.github.com", "codeload.github.com"}:
            raise ValueError("GitHub вернул неподдерживаемый адрес архива")
        redirect = super().redirect_request(req, fp, code, msg, headers, newurl)
        if redirect is not None and target.netloc != "api.github.com":
            redirect.remove_header("Authorization")
        return redirect


def github(path, token):
    request = urllib.request.Request("https://api.github.com/" + path,
                                     headers={"User-Agent": "Veltrix", "Accept": "application/vnd.github+json"})
    if token:
        request.add_unredirected_header("Authorization", "Bearer " + token)
    try:
        with urllib.request.build_opener(GitHubRedirect()).open(request, timeout=30) as response:
            data = response.read(MAX_ARCHIVE + 1)
    except urllib.error.HTTPError as exc:
        raise ValueError(f"GitHub вернул HTTP {exc.code}") from None
    except (OSError, urllib.error.URLError):
        raise ValueError("Нет связи с GitHub") from None
    if len(data) > MAX_ARCHIVE:
        raise ValueError("Архив GitHub слишком большой")
    return data


def git(root, *args, token=""):
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    if token:
        auth = base64.b64encode(("x-access-token:" + token).encode()).decode()
        env.update(GIT_CONFIG_COUNT="2", GIT_CONFIG_KEY_0="http.https://github.com/.extraHeader",
                   GIT_CONFIG_VALUE_0="Authorization: Basic " + auth,
                   GIT_CONFIG_KEY_1="http.followRedirects", GIT_CONFIG_VALUE_1="false")
    return subprocess.check_output(["git", "-C", str(root), *args], env=env, stderr=subprocess.PIPE, timeout=90)


def version(root):
    if (root / ".git").exists():
        try:
            return git(root, "rev-parse", "HEAD").decode().strip()
        except (OSError, subprocess.SubprocessError):
            return None
    value = read_json(root / VERSION).get("commit")
    return value if isinstance(value, str) and RELEASE_SHA.fullmatch(value) else None


def code_path(path):
    if path.is_absolute() or ".." in path.parts or path.suffix in {".db", ".sqlite", ".sqlite3", ".session"}:
        return False
    if path.name.startswith(".env") and path.name != ".env.example":
        return False
    if len(path.parts) == 1:
        return bool(re.fullmatch(r"[a-zA-Z0-9_]+\.py", path.name) or path.name in
                    {"README.md", "requirements.txt", ".env.example", ".gitignore", ".gitattributes"})
    return path.parts[:3] == ("web", "assets", "classic") or (
        path.parts[:2] == ("frontend", "classic") and "node_modules" not in path.parts)


def protected(path):
    return not code_path(PurePosixPath(path)) and path not in {
        "veltrix-ready.zip", "veltrix-updated.zip", "archive-2026-11-17T164916+0300.tar.gz", VERSION}


def extract_archive(archive, stage, *, prefix):
    extracted = set()
    with zipfile.ZipFile(archive) as source:
        if sum(item.file_size for item in source.infolist()) > MAX_ARCHIVE:
            raise ValueError("Распакованный архив слишком большой")
        for item in source.infolist():
            path = PurePosixPath(item.filename)
            if path.is_absolute() or ".." in path.parts or "\\" in item.filename:
                raise ValueError("Недопустимый путь в архиве")
            if prefix:
                path = PurePosixPath(*path.parts[1:])
            if item.is_dir() or not code_path(path):
                continue
            if (item.external_attr >> 16) & 0o170000 == 0o120000 or path in extracted:
                raise ValueError("Недопустимый файл в архиве")
            extracted.add(path)
            destination = stage.joinpath(*path.parts)
            destination.parent.mkdir(parents=True, exist_ok=True)
            with source.open(item) as incoming, destination.open("wb") as output:
                shutil.copyfileobj(incoming, output)


def validation_environment(stage, installed_root):
    env = {key: os.environ[key] for key in ("PATH", "SYSTEMROOT", "LANG") if key in os.environ}
    # Reuse the running interpreter's dependency search paths. In Pterodactyl
    # these can come from PYTHONPATH or a user site under the panel directory.
    roots = {stage.resolve(), installed_root.resolve(), Path.cwd().resolve()}
    paths = dict.fromkeys(str(path) for entry in sys.path if entry
                          and (path := Path(entry).resolve()) not in roots and path.exists())
    env["PYTHONPATH"] = os.pathsep.join(paths)
    return env


def validate_stage(stage, installed_root=None):
    index = stage / "web/assets/classic/index.html"
    if not all((stage / file).is_file() for file in ("main.py", "panel_update.py", "requirements.txt")) or not index.is_file():
        raise ValueError("В main нет совместимой сборки Veltrix для обновления")
    assets = re.findall(r'(?:src|href)="(/assets/classic/assets/[^"]+)"', index.read_text())
    if not assets or not all((stage / ("web" + asset)).is_file() for asset in assets):
        raise ValueError("В коммите нет полной сборки интерфейса")
    files = list(stage.rglob("*.py"))
    for file in files:
        compile(file.read_bytes(), str(file), "exec")
    if "panel_update.signal_ready(" not in (stage / "main.py").read_text():
        raise ValueError("В этом коммите нет проверки запуска после обновления")
    with tempfile.TemporaryFile() as output:
        run = subprocess.run([sys.executable, "-B", "-c", "import main"], cwd=stage, stdout=output,
                             stderr=output, timeout=30, check=False,
                             env=validation_environment(stage, installed_root or Path(__file__).parent))
        if run.returncode:
            output.seek(max(0, output.tell() - 8192))
            diagnostic = output.read().decode("utf-8", errors="replace")
            missing = re.search(r"ModuleNotFoundError: No module named '([a-zA-Z0-9_.]+)'", diagnostic)
            if missing:
                raise ValueError(f"В Python-окружении панели отсутствует модуль {missing[1]}.")
            incompatible = re.search(r"ImportError: cannot import name '([a-zA-Z0-9_.]+)' from '([a-zA-Z0-9_.]+)'", diagnostic)
            if incompatible:
                raise ValueError(f"Установленный модуль {incompatible[2]} не содержит {incompatible[1]}. Проверьте его версию.")
            raise ValueError("Код не загрузился в текущем окружении. Проверьте зависимости.")


def prepare(root, work, repo, target, token):
    archive = work / "update.zip"
    stage = work / "stage"
    stage.mkdir()
    git_install = (root / ".git").exists()
    previous = version(root)
    if git_install:
        if not previous or git(root, "status", "--porcelain", "--untracked-files=no").strip():
            raise ValueError("В Git-клоне есть несохранённые изменения")
        git(root, "fetch", "--no-tags", f"https://github.com/{repo}.git", target, token=token)
        try:
            git(root, "merge-base", "--is-ancestor", previous, target)
        except subprocess.CalledProcessError:
            raise ValueError("Истории Git разошлись. Fast-forward до main невозможен.") from None
        changed = git(root, "diff", "--name-only", "--no-renames", "-z", previous, target).decode().split("\0")
        if any(protected(path) for path in changed if path):
            raise ValueError("Коммит меняет файлы вне кода приложения")
        git(root, "archive", "--format=zip", f"--output={archive}", target)
    else:
        archive.write_bytes(github(f"repos/{repo}/zipball/{target}", token))
    extract_archive(archive, stage, prefix=not git_install)
    validate_stage(stage, root)
    save_json(work / "plan.json", {"git": git_install, "old": previous, "target": target, "repository": repo})
    shutil.copyfile(__file__, work / "apply.py")


def install_zip(root, work, target):
    stage, backups = work / "stage", work / "backup"
    old = read_json(root / VERSION)
    files = {path.relative_to(stage).as_posix() for path in stage.rglob("*")
             if path.is_file() and code_path(path.relative_to(stage))}
    stale = {name for name in old.get("files", []) if isinstance(name, str) and code_path(PurePosixPath(name))}
    existing_assets = root / "web/assets/classic"
    stale.update(path.relative_to(root).as_posix() for path in existing_assets.rglob("*") if path.is_file())
    changed = sorted(files | stale | {VERSION})
    present = []
    for name in changed:
        dest = root / name
        if not dest.resolve().is_relative_to(root) or dest.is_symlink() or (dest.exists() and not dest.is_file()):
            raise ValueError("Некорректный путь установки")
        if dest.exists():
            backup = backups / name
            backup.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(dest, backup)
            present.append(name)
    save_json(work / "backup.json", {"paths": changed, "present": present})
    for name in changed:
        dest = root / name
        if name == VERSION:
            continue
        if name in files:
            dest.parent.mkdir(parents=True, exist_ok=True)
            temporary = work / "replacement"
            shutil.copyfile(stage / name, temporary)
            os.replace(temporary, dest)
        else:
            dest.unlink(missing_ok=True)
    save_json(root / VERSION, {"commit": target, "files": sorted(files)})


def rollback(root, work, plan):
    if plan["git"]:
        if version(root) == plan["target"]:
            git(root, "reset", "--keep", plan["old"])
        return
    journal = read_json(work / "backup.json")
    present = set(journal.get("present", []))
    for name in journal.get("paths", []):
        dest = root / name
        if name in present:
            dest.parent.mkdir(parents=True, exist_ok=True)
            os.replace(work / "backup" / name, dest)
        else:
            dest.unlink(missing_ok=True)


def signal_ready(root):
    path = os.environ.pop("VELTRIX_UPDATE_READY", None)
    if path:
        save_json(Path(path), {"commit": version(root), "pid": os.getpid()})


def apply(root, work):
    plan = read_json(work / "plan.json")
    target = plan["target"]
    status = root / STATE
    handoff = root / HANDOFF
    handoff.unlink(missing_ok=True)
    child = None
    shutdown = False

    def forward(signum, _frame):
        nonlocal shutdown
        shutdown = True
        if child is not None and child.poll() is None:
            child.send_signal(signum)

    for signum in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signum, forward)

    def launch(ready=None):
        env = {**os.environ, "VELTRIX_UPDATE_MANAGED": "1"}
        env.pop("VELTRIX_UPDATE_READY", None)
        if ready is not None:
            env["VELTRIX_UPDATE_READY"] = str(ready)
        return subprocess.Popen([sys.executable, str(root / "main.py")], cwd=root, env=env)

    try:
        if plan["git"]:
            if version(root) != plan["old"] or git(root, "status", "--porcelain", "--untracked-files=no").strip():
                raise ValueError("Рабочая копия изменилась во время проверки")
            git(root, "merge", "--ff-only", "--no-overwrite-ignore", target)
        else:
            install_zip(root, work, target)
        ready = work / "ready.json"
        child = launch(ready)
        until = time.monotonic() + 40
        while child.poll() is None and time.monotonic() < until and not shutdown:
            if read_json(ready) == {"commit": target, "pid": child.pid}:
                save_json(status, {"phase": "success", "target": target, "repository": plan["repository"]})
                print(f"[UPDATE] Запущен коммит {target}", flush=True)
                break
            time.sleep(.2)
        else:
            raise ValueError("Новый процесс не подтвердил запуск нужного коммита")
    except Exception as exc:
        if child is not None and child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=8)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
        try:
            rollback(root, work, plan)
        except (OSError, subprocess.SubprocessError):
            save_json(status, {"phase": "error", "target": target, "message": "Сбой восстановления. Резервная копия сохранена.",
                               "repository": plan["repository"], "backup": work.name})
            raise
        message = str(exc) if isinstance(exc, ValueError) else "Ошибка установки"
        save_json(status, {"phase": "error", "target": target, "message": message + ". Прежние файлы восстановлены.",
                           "repository": plan["repository"]})
        print("[UPDATE] " + message, flush=True)
        child = launch() if not shutdown else None
    shutil.rmtree(work)
    result = child.wait() if child is not None else 0
    pending = read_json(handoff).get("work")
    if result == 0 and not shutdown and isinstance(pending, str) and re.fullmatch(r"update-[a-zA-Z0-9_]+", pending):
        next_work = root / "security" / pending
        if next_work.is_dir() and not next_work.is_symlink() and (next_work / "apply.py").is_file():
            os.execv(sys.executable, [sys.executable, str(next_work / "apply.py"), str(root), str(next_work)])
    return result


class PanelUpdate:
    def __init__(self, root, stop):
        self.root, self.stop = root, stop
        self.work = None
        self.lock = asyncio.Lock()
        self.status_file = root / STATE
        self.current = version(root)
        state = read_json(self.status_file)
        if state.get("phase") == "restart" and not os.getenv("VELTRIX_UPDATE_READY"):
            save_json(self.status_file, {**state, "phase": "error",
                      "message": "Предыдущий перезапуск не подтвердил установку. Проверьте текущую версию."})

    def snapshot(self):
        return {"current": self.current, "git": (self.root / ".git").exists(),
                "repository": "improving1337/veltrix", **read_json(self.status_file)}

    async def status(self, request):
        from aiohttp import web
        return web.json_response(self.snapshot())

    async def check_or_install(self, request):
        from aiohttp import web
        try:
            body = await request.json()
        except ValueError:
            return web.json_response({"error": "Некорректный запрос"}, status=400)
        operation = "check" if request.path.endswith("/check") else "install"
        result, status = await self.run_update(body, operation)
        return web.json_response(result, status=status)

    async def update_from_bot(self):
        source = "https://github.com/" + self.snapshot()["repository"]
        result, _ = await self.run_update({"repository": source}, "latest")
        return result

    async def run_update(self, body, operation):
        """Share the repository checks, staging and restart lock across HTTP and Telegram."""
        from automatic import env_value
        if self.lock.locked() or self.work:
            return {"error": "Обновление уже выполняется", "busy": True}, 409
        async with self.lock:
            work = None
            try:
                if not isinstance(body, dict):
                    raise ValueError("Некорректный запрос")
                repo = repository(body.get("repository"))
                token = body.get("token") or env_value("GITHUB_UPDATE_TOKEN", self.root)
                if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9_-]{0,255}", token):
                    raise ValueError("Некорректный формат токена GitHub")
                info = await asyncio.to_thread(github, f"repos/{repo}/commits/main", token)
                target = json.loads(info).get("sha")
                if not isinstance(target, str) or not RELEASE_SHA.fullmatch(target):
                    raise ValueError("GitHub не вернул SHA коммита main")
                result = {"current": self.current, "target": target, "available": target != self.current}
                if operation == "check":
                    saved = read_json(self.status_file)
                    if saved.get("repository") != repo:
                        save_json(self.status_file, {**saved, "repository": repo})
                    return result, 200
                if not result["available"]:
                    return result, 200
                if operation != "latest" and body.get("commit") != target:
                    raise ValueError("Ветка main изменилась. Проверьте версию ещё раз.")
                self.status_file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                work = Path(tempfile.mkdtemp(prefix="update-", dir=self.status_file.parent))
                await asyncio.to_thread(prepare, self.root, work, repo, target, token)
                save_json(self.status_file, {"phase": "restart", "repository": repo, "target": target})
                self.work = work
                asyncio.get_running_loop().call_later(.4, self.stop.set)
                return {**result, "restarting": True}, 200
            except (OSError, ValueError, SyntaxError, zipfile.BadZipFile, subprocess.SubprocessError) as exc:
                if work:
                    shutil.rmtree(work, ignore_errors=True)
                detail = str(exc) if isinstance(exc, ValueError) else "Не удалось проверить обновление"
                return {"error": detail}, 400

    def register(self, app):
        app.router.add_get("/api/update", self.status)
        app.router.add_post("/api/update/check", self.check_or_install)
        app.router.add_post("/api/update/install", self.check_or_install)

    def restart(self):
        if self.work:
            if os.getenv("VELTRIX_UPDATE_MANAGED") == "1":
                save_json(self.root / HANDOFF, {"work": self.work.name})
                return
            os.execv(sys.executable, [sys.executable, str(self.work / "apply.py"),
                                      str(self.root), str(self.work)])


if __name__ == "__main__":
    raise SystemExit(apply(Path(sys.argv[1]), Path(sys.argv[2])))
