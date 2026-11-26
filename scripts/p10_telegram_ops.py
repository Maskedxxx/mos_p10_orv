"""Явные команды владельца. Модель не вызывает эти операции."""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
from datetime import datetime
from pathlib import Path

from scripts import p10_health
from scripts.p10_telegram_tools import DEV, DIRS, FILES

PROD = Path.home() / "projects/p10-orv"
COMMANDS = {"/restart_dev", "/restart_prod", "/commit", "/push", "/deploy"}
HASH = re.compile(r"[0-9a-f]{7,40}")
PATH = re.compile(r"[\w./-]+")


class CommandError(Exception):
    pass


def execute(*args: str, root: Path, timeout: int = 25) -> str:
    env = {key: os.environ[key] for key in ("HOME", "PATH", "LANG", "LC_ALL", "SSH_AUTH_SOCK",
                                             "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS")
           if key in os.environ}
    result = subprocess.run(args, cwd=root, text=True, capture_output=True, timeout=timeout, env=env)
    if result.returncode:
        raise CommandError(f"{args[0]} вернул код {result.returncode}. Подробнее — при ручной проверке на Spark.")
    return result.stdout.strip()


def git(root: Path, *args: str) -> str:
    return execute("git", "-c", "core.hooksPath=/dev/null", *args, root=root, timeout=45)


def file_allowed(name: str) -> bool:
    path = Path(name)
    if not PATH.fullmatch(name) or path.is_absolute() or ".." in path.parts or str(path) != name:
        return False
    if name in FILES:
        return not (DEV / name).is_symlink()
    if len(path.parts) < 2 or path.parts[0] not in DIRS or any(part.startswith(".") for part in path.parts):
        return False
    target = DEV / name
    return not target.is_dir() and not target.is_symlink() and target.resolve().is_relative_to(DEV / path.parts[0])


def commit(argument: str) -> str:
    paths = argument.split()
    if not paths or not all(file_allowed(path) for path in paths):
        raise CommandError("Укажите файлы dev после /commit, например /commit app/web.py tests/test_web.py")
    if git(DEV, "diff", "--cached", "--name-only"):
        raise CommandError("В индексе Git уже есть подготовленные изменения.")
    git(DEV, "add", "--", *paths)
    try:
        git(DEV, "commit", "-m", "Обновить P-10 по поручению владельца", "--only", "--", *paths)
    except CommandError:
        git(DEV, "restore", "--staged", "--", *paths)
        raise
    return "Создан коммит " + git(DEV, "rev-parse", "HEAD")


def revision(argument: str) -> str:
    if not HASH.fullmatch(argument):
        raise CommandError("Укажите хеш коммита из dev.")
    commit_id = git(DEV, "rev-parse", "--verify", f"{argument}^{{commit}}")
    git(DEV, "merge-base", "--is-ancestor", commit_id, "HEAD")
    return commit_id


def idle(root: Path, unit: str) -> None:
    pid = int(execute("systemctl", "--user", "show", unit, "-p", "MainPID", "--value", root=root) or "0")
    if not pid:
        return
    proc = Path(f"/proc/{pid}")
    for file in (proc / "task").glob("*/children"):
        try:
            if file.read_text().strip():
                raise CommandError("Есть работающие подпроцессы. Дождитесь окончания текущих задач.")
        except FileNotFoundError:
            continue
    try:
        start_ticks = int((proc / "stat").read_text().rsplit(")", 1)[1].split()[19])
        started = time.time() - float(Path("/proc/uptime").read_text().split()[0]) + start_ticks / os.sysconf("SC_CLK_TCK")
    except FileNotFoundError:
        return
    journal = root / "var/logs/service.jsonl"
    pending = set()
    if journal.is_file():
        with journal.open(encoding="utf-8") as file:
            for line in file:
                try:
                    item = json.loads(line)
                    if datetime.fromisoformat(item["ts"]).timestamp() < started:
                        continue
                except (ValueError, KeyError):
                    continue
                if item.get("event") in {"run_queued", "run_started"}:
                    pending.add(item.get("run_id"))
                if item.get("event") == "run_finished":
                    pending.discard(item.get("run_id"))
    if pending:
        raise CommandError("В сервисе есть активные или ожидающие прогоны.")


def verify_web(url: str) -> None:
    for _ in range(8):
        if p10_health.check(lambda: p10_health.login_page(url)) is None:
            return
        time.sleep(2)
    raise CommandError("После запуска страница входа не подтвердила готовность. Проверьте журнал сервиса.")


def restart(root: Path, unit: str, port: int, *, before=None) -> str:
    idle(root, unit)
    if before is not None:
        before()
    execute("systemctl", "--user", "restart", unit, root=root)
    verify_web(f"http://127.0.0.1:{port}/login")
    if root == PROD:
        verify_web(p10_health.PUBLIC_URL + "/login")
    return f"{'Прод' if root == PROD else 'Dev'} перезапущен. Страница входа отвечает."


def deploy(argument: str) -> str:
    commit_id = revision(argument)
    if git(PROD, "status", "--porcelain") or git(PROD, "branch", "--show-current") != "dev":
        raise CommandError("Продовая папка должна быть чистой и находиться на ветке dev.")
    git(PROD, "merge-base", "--is-ancestor", "HEAD", commit_id)
    return restart(PROD, "p10-web.service", 8030,
                   before=lambda: git(PROD, "merge", "--ff-only", commit_id)) + f" Коммит {commit_id[:7]}."


def run(command: str, argument: str) -> str:
    try:
        if command == "/commit":
            return commit(argument)
        if command == "/push":
            commit_id = revision(argument)
            git(DEV, "push", "origin", f"{commit_id}:refs/heads/dev")
            return f"Коммит {commit_id[:7]} отправлен в GitHub, ветка dev."
        if command == "/deploy":
            return deploy(argument)
        if argument:
            raise CommandError("Для перезапуска достаточно точной команды без аргументов.")
        if command == "/restart_dev":
            return restart(DEV, "p10-web-dev.service", 8031)
        if command == "/restart_prod":
            return restart(PROD, "p10-web.service", 8030)
        raise CommandError("Неизвестная команда.")
    except CommandError as error:
        return str(error)
