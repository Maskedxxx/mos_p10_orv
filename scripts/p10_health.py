"""Проверки P-10 и уведомления Telegram. Запуск: python -m scripts.p10_health."""
from __future__ import annotations

import argparse
import json
import logging
import os
import subprocess
import tempfile
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from app import config, garant_limits

LOG = logging.getLogger(__name__)
MOSCOW = ZoneInfo("Europe/Moscow")
PUBLIC_URL = "https://p10-orv.ru.tuna.am"
DIRECT = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def login_page(url: str) -> str | None:
    with DIRECT.open(url, timeout=10) as response:
        if response.status != 200 or "Платформа ОРВ" not in response.read(512_000).decode(errors="replace"):
            return "вместо страницы входа пришёл другой ответ"
    return None


def codex_check() -> str | None:
    from app import runner

    if config.LLM_BACKEND != "codex":
        return "для проверки требуется настройка Codex"
    # Технический запрос не должен появляться в истории пользовательских прогонов.
    with tempfile.TemporaryDirectory(prefix="p10-health-") as folder:
        result = runner.call_text("Верни ровно P10_HEALTH_OK.", None,
                                  run_id=str(Path(folder) / "health"), trace_name="codex.raw.json",
                                  allowed_tools=[], max_attempts=1, timeout_s=60)
    if not result.ok or (result.value or "").strip() != "P10_HEALTH_OK":
        return "Codex не вернул ожидаемый ответ"
    return None


def garant_api() -> str | None:
    limits = garant_limits.limits(fresh=True)
    if limits is None or garant_limits.EXPORT not in limits:
        return "API не подтвердил доступ или не вернул лимиты"
    return None


def garant_web() -> str | None:
    # Знакомый номер документа из проверок инструмента. Читаем первую часть без выгрузки.
    result = subprocess.run(
        ["docker", "exec", "-i", os.environ.get("P10_GARANT_BROWSER_CONTAINER", "p10-garant-browser"), "timeout", "40s",
         "node", "/app/p10/garant_web.cjs"],
        input=json.dumps({"action": "page", "topic": "409114710", "page": 1}) + "\n",
        text=True, capture_output=True, timeout=45, check=False,
    )
    if result.returncode != 0:
        return "браузер не ответил на пробное чтение"
    answer = json.loads(result.stdout)
    if not answer.get("ok"):
        if (answer.get("error") or {}).get("code") == "auth_required":
            return "нужен повторный вход в интернет-версию"
        return "не удалось прочитать контрольный документ"
    if not str(answer.get("content") or "").strip():
        return "контрольный документ вернул пустой текст"
    return None


CHECKS = {
    "Приложение": (lambda: login_page(f"http://127.0.0.1:{config.WEB_PORT}/login"), 60),
    "Публичный адрес": (lambda: login_page(PUBLIC_URL + "/login"), 60),
    "Codex": (codex_check, 3600),
    "ГАРАНТ API": (garant_api, 300),
    "ГАРАНТ в браузере": (garant_web, 900),
}


def check(fn):
    try:
        return fn()
    except urllib.error.HTTPError as error:
        return f"HTTP {error.code}"
    except Exception as error:
        # Исключения сетевых библиотек могут содержать адреса с токенами.
        LOG.warning("Проверка %s завершилась с %s", fn.__name__, type(error).__name__)
        return "проверка не получила ожидаемый ответ"


def due(entry: dict, timestamp: float, interval: int) -> bool:
    if entry.get("error"):
        interval = min(interval, 300)
    return timestamp - entry.get("checked_at", 0) >= interval - 10


def record(entry: dict, error: str | None, timestamp: float) -> None:
    entry.update(checked_at=timestamp, error=error)
    if error:
        entry["failures"] = entry.get("failures", 0) + 1
        entry.setdefault("first_failure", timestamp)
        if entry["failures"] >= 2:
            entry.setdefault("incident_start", entry["first_failure"])
            entry["incident_error"] = error
            entry.pop("recovered_at", None)
    else:
        entry["failures"] = 0
        entry.pop("first_failure", None)
        if "incident_start" in entry:
            entry.setdefault("recovered_at", timestamp)


def incident(name: str, entry: dict, timestamp: float) -> str | None:
    if "recovered_at" in entry:
        minutes = max(1, int((entry["recovered_at"] - entry["incident_start"]) / 60))
        if "alert_sent" not in entry:
            return f"🟢 Сбой в P-10 уже устранён · {name}\n{entry['incident_error']}. Простой около {minutes} мин."
        return f"🟢 P-10 восстановился · {name}\nПростой около {minutes} мин."
    if entry.get("failures", 0) >= 2:
        last = entry.get("alert_sent")
        if last is None or timestamp - last >= 3 * 3600:
            heading = "🔴 Сбой" if last is None else "🔴 Сбой продолжается"
            return f"{heading} в P-10 · {name}\n{entry['incident_error']}."
    return None


def alert_sent(entry: dict, timestamp: float) -> None:
    if "recovered_at" in entry:
        for key in ("recovered_at", "incident_start", "incident_error", "alert_sent"):
            entry.pop(key, None)
    else:
        entry["alert_sent"] = timestamp


def report(entries: dict, now: datetime) -> str:
    healthy = all(name in entries and not entries[name].get("error") for name in CHECKS)
    heading = "✅ Проверки P-10 в норме" if healthy else "⚠️ В проверках P-10 есть замечания"
    lines = [f"{heading} · {now:%d.%m.%Y %H:%M} МСК"]
    for name in CHECKS:
        item = entries.get(name)
        if not item:
            lines.append(f"• {name} — проверка ещё не запускалась")
            continue
        time = datetime.fromtimestamp(item["checked_at"], MOSCOW)
        state = item.get("error") or "OK"
        lines.append(f"• {name} — {state} ({time:%H:%M})")
    return "\n".join(lines)


def send(text: str) -> bool:
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat:
        LOG.error("Для P-10 не настроен бот или получатель Telegram")
        return False
    payload = {"chat_id": chat, "text": text[:4000]}
    topic = os.environ.get("TELEGRAM_MESSAGE_THREAD_ID", "").strip()
    if topic:
        if not topic.isdecimal():
            LOG.error("Некорректный номер темы Telegram")
            return False
        payload["message_thread_id"] = int(topic)
    proxy = os.environ.get("P10_TELEGRAM_PROXY", "").strip()
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({"https": proxy} if proxy else None))
    try:
        request = urllib.request.Request(
            f"https://api.telegram.org/bot{token}/sendMessage",
            data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"},
        )
        with opener.open(request, timeout=10) as response:
            if json.load(response).get("ok") is True:
                return True
    except urllib.error.HTTPError as error:
        LOG.error("Telegram отклонил сообщение (HTTP %s)", error.code)
        return False
    except (OSError, ValueError) as error:
        LOG.error("Не удалось связаться с Telegram (%s)", type(error).__name__)
        return False
    LOG.error("Telegram не подтвердил отправку")
    return False


def save(path: Path, state: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


def cycle(path: Path, now: datetime, probe_only: bool = False) -> None:
    if probe_only or not path.exists():
        state = {}
    else:
        state = json.loads(path.read_text(encoding="utf-8"))
    entries = state.setdefault("checks", {})
    timestamp = now.timestamp()
    today = now.date().isoformat()
    report_due = now.hour >= 9 and state.get("daily_report") != today
    # Перед сводкой обновляем редкие проверки один раз, даже если Telegram временно недоступен.
    refresh = report_due and state.get("daily_checked") != today
    selected = {
        name: fn for name, (fn, seconds) in CHECKS.items()
        if probe_only or refresh or due(entries.get(name, {}), timestamp, seconds)
    }
    with ThreadPoolExecutor(max_workers=len(CHECKS)) as pool:
        tasks = {name: pool.submit(check, fn) for name, fn in selected.items()}
        for name, task in tasks.items():
            record(entries.setdefault(name, {}), task.result(), timestamp)
    if probe_only:
        print(report(entries, datetime.now(MOSCOW)))
        return
    if refresh:
        state["daily_checked"] = today
    save(path, state)
    pending = [(entry, text) for name, entry in entries.items()
               if (text := incident(name, entry, timestamp))]
    if pending and send("\n\n".join(text for _, text in pending)):
        for entry, _ in pending:
            alert_sent(entry, timestamp)
        save(path, state)
    if report_due and send(report(entries, datetime.now(MOSCOW))):
        state["daily_report"] = today
        save(path, state)


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--probe", action="store_true", help="проверить узлы и вывести результат без Telegram")
    args = parser.parse_args()
    cycle(config.PROJECT_ROOT / "var" / "health" / "state.json", datetime.now(MOSCOW), args.probe)


if __name__ == "__main__":
    main()
