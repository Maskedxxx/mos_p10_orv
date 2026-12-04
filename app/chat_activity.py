"""Последнее подтверждённое событие хода, общее для всех вкладок беседы."""
import json
from datetime import datetime
from pathlib import Path
from tempfile import NamedTemporaryFile

from app.agent_events import codex_tool_event
from app.chat_common import tool_step_text
from app import chat_editor


def read(root):
    try:
        return json.loads((root / "activity.json").read_text())
    except FileNotFoundError:
        return {}


def update(root, state, action, progress=None):
    value = dict(state=state, action=action, updated_at=datetime.now().isoformat(timespec="seconds"), progress=progress)
    with NamedTemporaryFile(mode="w", dir=root, delete=False) as out:
        json.dump(value, out, ensure_ascii=False)
    Path(out.name).replace(root / "activity.json")


def event(root, raw):
    tool = codex_tool_event(raw)
    if not tool:
        return
    name = tool["name"]
    args = tool["input"]
    working = tool["status"] in ("in_progress", "started")
    action = tool_step_text(name, args) or "Выполняю запрос"
    if name.endswith("__read_document"):
        query = " ".join(str(args.get("query") or "").split())[:80]
        action = ("Читаю фрагмент" if working else "Прочитан фрагмент") + (f" «{query}»" if query else " документа")
    elif not working:
        action = {
            "apply_changes": "Правки сохранены",
            "export_document": "Документ подготовлен для скачивания",
            "track_items": "Обновлён список пунктов",
            "edit_status": "Проверена рабочая версия",
            "prepare_garant_act": "Исходный акт подготовлен",
            "create_file": "Файл создан",
            "garant_search": "Получены результаты поиска в ГАРАНТе",
        }.get(name.split("__")[-1], "Завершён шаг: " + action)
    if tool["is_error"] or (isinstance(tool["answer"], dict) and tool["answer"].get("isError")):
        action = "Инструмент вернул ошибку"
    progress = read(root).get("progress")
    if not working and name.split("__")[-1] in ("apply_changes", "set_links", "replace_section", "insert_table_row", "track_items", "edit_status") and args.get("document_id"):
        items = chat_editor.state(root, args["document_id"])["items"]
        progress = ({"total":len(items), "applied":sum(x["status"] == "applied" for x in items.values()),
                     "skipped":sum(x["status"] == "skipped" for x in items.values())} if items else None)
    update(root, "running", action[:160], progress)


def label(activity):
    if not activity:
        return "Помощник работает…"
    updated = datetime.fromisoformat(activity["updated_at"])
    age = max(0, int((datetime.now() - updated).total_seconds()))
    stamp = updated.strftime("%H:%M:%S")
    if age >= 60 and activity["state"] in ("running", "queued"):
        stamp += f" · последнее событие {age // 60} мин назад"
    s = f"{activity['action']} · {stamp}"
    p = activity["progress"]
    if p:
        s += f" · Обработано {p['applied'] + p['skipped']} из {p['total']} (применено {p['applied']}, отложено {p['skipped']})"
    return s
