"""Личный Telegram-вход владельца P-10. Одна задача агента за раз."""
from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from app import problems
from scripts import p10_telegram_agent, p10_telegram_ops
from scripts.p10_health import save

LOG = logging.getLogger(__name__)
PROD = Path.home() / "projects/p10-orv"
STATE = PROD / "var/telegram-agent/state.json"
HEALTH = PROD / "var/health/state.json"
FEEDBACK_HEADER = re.compile(r"💬 P-10 · Новое замечание № (\d+)")
MAX_AGE = 600
HELP = (
    "Напишите вопрос или ответьте на уведомление. /new — новая задача, "
    "/status — состояние P-10, /dev текст — поручение с правками в dev. "
    "/restart_dev и /restart_prod — перезапуск, /commit файлы — коммит, /push хеш и /deploy хеш — отправка и выкладка."
)


class Bot:
    def __init__(self) -> None:
        token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
        self.chat = int(os.environ.get("TELEGRAM_CHAT_ID", "0"))
        self.owner = int(os.environ.get("TELEGRAM_OWNER_ID", "0"))
        if not token or self.owner <= 0 or self.chat != self.owner:
            raise ValueError("Нужны токен и подтверждённый личный Telegram-аккаунт владельца")
        self.base = f"https://api.telegram.org/bot{token}/"
        proxy = os.environ.get("P10_TELEGRAM_PROXY")
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({"https": proxy} if proxy else None))
        self.writable = os.environ.get("P10_TELEGRAM_WRITES") == "1"

    def call(self, method: str, payload: dict):
        request = urllib.request.Request(self.base + method, data=json.dumps(payload).encode(),
                                         headers={"Content-Type": "application/json"})
        try:
            with self.opener.open(request, timeout=12) as reply:
                data = json.load(reply)
                if data.get("ok") is True:
                    return data.get("result")
        except urllib.error.HTTPError as error:
            LOG.warning("Telegram %s: HTTP %s", method, error.code)
            return None
        except (OSError, ValueError) as error:
            LOG.warning("Telegram %s: %s", method, type(error).__name__)
            return None
        LOG.warning("Telegram %s не подтвердил запрос", method)
        return None

    def reply(self, text: str, message_id: int | None) -> int | None:
        payload = {"chat_id": self.chat, "text": text[:3900], "link_preview_options": {"is_disabled": True}}
        if message_id:
            payload["reply_parameters"] = {"message_id": message_id, "allow_sending_without_reply": True}
        sent = self.call("sendMessage", payload)
        return sent["message_id"] if isinstance(sent, dict) else None


def owner_message(update: dict, owner: int, chat_id: int, now: float) -> dict | None:
    message = update.get("message") or {}
    sender = message.get("from") or {}
    chat = message.get("chat") or {}
    if sender.get("id") != owner or sender.get("is_bot") or chat.get("id") != chat_id or chat.get("type") != "private":
        return None
    if message.get("sender_chat") or message.get("forward_origin") or message.get("via_bot"):
        return None
    age = now - message.get("date", 0)
    text = message.get("text")
    if not -30 <= age <= MAX_AGE or not isinstance(text, str) or not text.strip():
        return None
    return message


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def topic_for(message: dict, state: dict, bot_id: int) -> tuple[str, dict]:
    mid = message["message_id"]
    quoted = message.get("reply_to_message") or {}
    if quoted:
        old = state["references"].get(str(quoted.get("message_id")))
        if old:
            return old, state["topics"].get(old, {}).get("event", {})
        if (quoted.get("from") or {}).get("id") == bot_id:
            header = (quoted.get("text") or "").split("\n", 1)[0]
            match = FEEDBACK_HEADER.fullmatch(header)
            if match:
                number = int(match.group(1))
                return f"feedback:{number}", {"feedback": number}
            if "P-10" in header:
                return f"event:{quoted['message_id']}", {"notification": quoted["text"][:2500]}
        return f"task:{mid}", {}
    current = state.get("active")
    if message["text"].split(maxsplit=1)[0] == "/new" or not current:
        return f"task:{mid}", {}
    return current, state["topics"].get(current, {}).get("event", {})


def enqueue(state: dict, message: dict, bot_id: int) -> None:
    mid = message["message_id"]
    if str(mid) in state["references"]:
        return
    topic, event = topic_for(message, state, bot_id)
    state["references"][str(mid)] = topic
    state["topics"].setdefault(topic, {"event": event})
    state["active"] = topic
    state["queue"].append({"message": mid, "topic": topic, "text": message["text"], "received": message["date"]})


def operational_context() -> dict:
    units = ("p10-web.service", "p10-tuna.service", "p10-garant-browser.service", "p10-health.timer")
    try:
        status = subprocess.run(["systemctl", "--user", "show", *units, "-p", "Id", "-p", "ActiveState",
                                 "-p", "NRestarts", "-p", "Result"], capture_output=True, text=True, timeout=5)
        versions = subprocess.run(["git", "-C", str(PROD), "log", "-3", "--format=%h %s"],
                                  capture_output=True, text=True, timeout=5)
        values = {"systemd": status.stdout[:3000], "production_commits": versions.stdout[:2000]}
    except (OSError, subprocess.SubprocessError):
        values = {}
    watchdog = PROD / "var/logs/watchdog.log"
    if watchdog.is_file():
        with watchdog.open("rb") as file:
            file.seek(max(0, watchdog.stat().st_size - 6000))
            values["watchdog"] = file.read().decode(errors="replace").splitlines()[-20:]
    return values


def evidence(event: dict) -> dict:
    result = {"event": event, "checks": read_json(HEALTH).get("checks", {}), **operational_context()}
    if "feedback" in event:
        row = next((r for r in problems.read_problems() if r["num"] == event["feedback"]), None)
        if row:
            result["feedback"] = {k: row.get(k) for k in ("num", "at", "section", "text", "page", "run_id", "chat_id")}
            result["feedback"]["text"] = result["feedback"]["text"][:12_000]
    return result


def work(job: dict, topic: dict, writable: bool) -> tuple[str, str | None]:
    text = job["text"].strip()
    parts = text.split(maxsplit=1)
    command = parts[0] if parts else ""
    rest = parts[1] if len(parts) > 1 else ""
    if command in ("/start", "/help") or (command == "/new" and not rest.strip()):
        return HELP, None
    if command == "/status":
        checks = read_json(HEALTH).get("checks", {})
        lines = [f"• {name} — {item.get('error') or 'OK'}" for name, item in checks.items()]
        return "\n".join(lines) or "Проверки ещё не записаны.", None
    if command in p10_telegram_ops.COMMANDS:
        if not writable:
            return "Команды изменения проекта пока выключены.", None
        return p10_telegram_ops.run(command, rest.strip()), None
    wants_write = command == "/dev"
    if wants_write and not writable:
        return "Правки через Telegram пока выключены.", None
    if command in ("/new", "/dev"):
        text = rest.strip()
    if command.startswith("/") and command not in ("/new", "/dev"):
        return HELP, None
    if not text:
        return HELP, None
    return p10_telegram_agent.turn(text, evidence(topic.get("event", {})), topic.get("session"), wants_write)


def add_diagnostics(state: dict) -> bool:
    """Одна автоматическая диагностика на подтверждённый сбой. Доступ только на чтение."""
    checks = read_json(HEALTH).get("checks", {})
    changed = False
    for name, entry in checks.items():
        if name == "Codex" or entry.get("failures", 0) < 2 or not entry.get("incident_start"):
            continue
        key = f"incident:{name}:{int(entry['incident_start'])}"
        if key in state["topics"]:
            continue
        state["topics"][key] = {"event": {"incident": name, "cause": entry.get("incident_error")}}
        state["queue"].append({"message": None, "topic": key, "received": time.time(),
                               "text": f"Диагностируй сбой проверки {name}. Предложи, что проверить дальше."})
        changed = True
    return changed


def run(bot: Bot, bot_id: int, state: dict, path: Path) -> None:
    if entry := state.pop("running", None):
        state["outbox"].append({"job": entry, "answer": "Задача прервалась при перезапуске. Уточните состояние перед повтором."})
        save(path, state)
    future = None
    with ThreadPoolExecutor(max_workers=1) as pool:
        while True:
            if future is not None and future.done():
                job = state["running"]
                try:
                    answer, thread = future.result()
                    if thread:
                        state["topics"][job["topic"]]["session"] = thread
                except Exception as error:
                    LOG.warning("Задача завершилась с %s", type(error).__name__)
                    answer = "Не удалось получить результат задачи. Повторите запрос или проверьте журнал агента."
                if job["message"] is None:
                    answer = f"🔎 Диагностика P-10\n{answer}"
                state["outbox"].append({"job": job, "answer": answer})
                state.pop("running")
                save(path, state)
                future = None
            if state["outbox"]:
                first = state["outbox"][0]
                sent = bot.reply(first["answer"], first["job"]["message"])
                if sent is not None:
                    state["references"][str(sent)] = first["job"]["topic"]
                    del state["outbox"][0]
                    save(path, state)
            if os.environ.get("P10_TELEGRAM_AUTO_DIAGNOSIS") == "1" and add_diagnostics(state):
                save(path, state)
            if future is None and state["queue"]:
                job = state["queue"].pop(0)
                if time.time() - job["received"] > MAX_AGE:
                    state["outbox"].append({"job": job, "answer": "Задача устарела в очереди. Отправьте её заново."})
                    save(path, state)
                else:
                    state["running"] = job
                    save(path, state)
                    future = pool.submit(work, job, state["topics"][job["topic"]].copy(), bot.writable)
            incoming = bot.call("getUpdates", {"timeout": 4, "offset": state["offset"],
                                              "allowed_updates": ["message"]})
            if not isinstance(incoming, list):
                time.sleep(5)
                continue
            if incoming:
                now = time.time()
                for update in incoming:
                    if update["update_id"] < state["offset"]:
                        continue
                    if message := owner_message(update, bot.owner, bot.chat, now):
                        enqueue(state, message, bot_id)
                    state["offset"] = update["update_id"] + 1
                save(path, state)


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    bot = Bot()
    identity = bot.call("getMe", {})
    if not identity:
        raise SystemExit("Telegram не подтвердил токен бота")
    state = read_json(STATE)
    for key, default in (("offset", 0), ("queue", []), ("outbox", []), ("topics", {}), ("references", {})):
        state.setdefault(key, default)
    run(bot, identity["id"], state, STATE)


if __name__ == "__main__":
    main()
