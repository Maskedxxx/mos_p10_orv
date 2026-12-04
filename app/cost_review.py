"""Проверка предложений расчётов и добавление подтверждённых таблиц в Excel."""
from __future__ import annotations

import hashlib
import json
import threading
from io import BytesIO
from pathlib import Path

from openpyxl import load_workbook
from openpyxl.formula.translate import Translator
from openpyxl.styles import Alignment, Font, PatternFill

from app.cost_calculator import calculate, for_act_types, get_template
from app.excel_format import minimum_font
from app.trace import run_dir, save_json

_LOCK = threading.RLock()
PROPOSALS = "09_costs_proposals.json"
REVIEW = "09_costs_review.json"
MAP = "06_map.json"


def _map_hash(root: Path) -> str:
    path = root / MAP
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else ""


def _read(root: Path, name: str, default):
    path = root / name
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else default


def review(run_id: str, act_types: list[str]) -> dict:
    root = run_dir(run_id)
    existing = _read(root, REVIEW, None)
    if existing is not None:
        existing["outdated"] = existing.get("map_hash") != _map_hash(root)
        return existing
    proposals = _read(root, PROPOSALS, {})
    allowed = {x["name"] for x in for_act_types(act_types)}
    items = []
    for candidate in proposals.get("calculations", []):
        name = candidate.get("template")
        if name not in allowed:
            continue
        fields = get_template(name)["fields"]
        inputs = {f["cell"] for f in fields if f["kind"] == "input"}
        if name == "5. Доработка документов":
            inputs.add("C5")
        found = {v["cell"]: v["value"] for v in candidate.get("values", []) if v.get("cell") in inputs}
        sources = {v["cell"]: v.get("source", "") for v in candidate.get("values", []) if v.get("cell") in inputs}
        items.append({"template": name, "map_row": candidate.get("map_row"),
                      "effect_index": candidate.get("effect_index"), "reason": candidate.get("reason", ""),
                      "values": found, "sources": sources, "confirmed": False})
    return {"map_hash": _map_hash(root), "revision": 0, "outdated": False, "items": items,
            "note": proposals.get("note", "")}


def save_items(run_id: str, state: dict) -> None:
    with _LOCK:
        if state.get("map_hash") != _map_hash(run_dir(run_id)):
            raise ValueError("Карта гипотез изменилась. Сначала обновите предложения расчётов.")
        stored = _read(run_dir(run_id), REVIEW, None)
        if stored is not None and stored.get("revision", 0) != state.get("revision", 0):
            raise ValueError("Расчёты изменились в другой вкладке. Обновите страницу.")
        for item in state["items"]:
            if not item.get("confirmed"):
                continue
            result = calculate(item["template"], item["values"], item.get("extra_goods"))
            unused = ({"C3", "C4"} if item["template"] == "5. Доработка документов"
                      and item["values"].get("C5") not in (None, "") else set())
            if any(f["value"] is None and f["cell"] not in unused for f in result["fields"]):
                raise ValueError("Нельзя подтвердить расчёт с незаполненными показателями.")
            if (item["template"] in ("3. Предоставление документов", "4. Бумаж. документооборот")
                    and item.get("basis") not in ("субъекты регулирования", "заявки")):
                raise ValueError("Выберите: субъекты регулирования или заявки.")
            if any(not str(g.get("name") or "").strip() for g in item.get("extra_goods", [])):
                raise ValueError("Укажите названия дополнительных товаров или услуг.")
        from app.sessions import reopen_session
        reopen_session(run_id)
        state["revision"] = state.get("revision", 0) + 1
        save_json(run_id, REVIEW, {k: v for k, v in state.items() if k != "outdated"})



def excel_with_costs(run_id: str, path: Path) -> bytes | None:
    state = _read(run_dir(run_id), REVIEW, None)
    if not state:
        return None
    if state.get("map_hash") != _map_hash(run_dir(run_id)):
        raise ValueError("Карта гипотез изменилась. Проверьте расчёты заново.")
    selected = [item for item in state["items"] if item.get("confirmed")]
    if not selected:
        return None
    book = load_workbook(path)
    if "Расчёты" in book.sheetnames:
        raise ValueError("В исходной книге уже есть лист «Расчёты».")
    ws = book.create_sheet("Расчёты")
    ws.column_dimensions["A"].width = 10
    ws.column_dimensions["B"].width = 76
    ws.column_dimensions["C"].width = 22
    ws.column_dimensions["D"].width = 48
    ws.column_dimensions["F"].width = 40
    ws.column_dimensions["G"].width = 20
    ws.column_dimensions["H"].width = 20
    start = 1
    for item in selected:
        computed = calculate(item["template"], item["values"], item.get("extra_goods"))
        offset = start - 1
        ws.merge_cells(start_row=start, start_column=1, end_row=start, end_column=4)
        title = ws.cell(start, 1, computed["title"])
        title.font = Font(name="Arial", size=14, bold=True, color="1C4667")
        title.alignment = Alignment(vertical="center", wrap_text=True)
        ws.row_dimensions[start].height = 45
        for column, label in enumerate(("№", "Показатель", "Значение", "Источник"), 1):
            cell = ws.cell(start + 1, column, label)
            cell.font = Font(name="Arial", size=14, bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="1C4667")
            cell.alignment = Alignment(vertical="center")
        ws.row_dimensions[start + 1].height = 28
        definitions = {f["cell"]: f for f in get_template(item["template"])["fields"]}
        bottom = start + 1
        for field in computed["fields"]:
            source_row = int(field["cell"][1:])
            row = source_row + offset
            bottom = max(bottom, row)
            original = definitions[field["cell"]]
            direct = (item["template"] == "5. Доработка документов"
                      and field["cell"] == "C5" and field["cell"] in item["values"])
            value = field["value"]
            if field["kind"] == "formula" and not direct:
                value = Translator(original["value"], origin=field["cell"]).translate_formula(f"C{row}")
            ws.cell(row, 1, field["number"])
            ws.cell(row, 2, item.get("labels", {}).get(field["cell"], field["name"]))
            ws.cell(row, 3, value)
            ws.cell(row, 4, item.get("sources", {}).get(field["cell"], ""))
            if field["kind"] == "fixed" and field["value"] in (0.08, 0.302):
                ws.cell(row, 3).number_format = "0.0%"
            elif field["kind"] == "formula":
                ws.cell(row, 3).number_format = "#,##0"
            for cell in ws[row][:4]:
                cell.font = Font(name="Arial", size=14)
                cell.alignment = Alignment(vertical="center", wrap_text=True)
            text_lines = max(1, (len(str(ws.cell(row, 2).value or "")) + 65) // 66,
                             (len(str(ws.cell(row, 4).value or "")) + 38) // 39)
            ws.row_dimensions[row].height = max(25, 19 * text_lines)
        if item.get("basis"):
            first = start + 2
            ws.cell(first, 4, f'Выбрано: {item["basis"]}. ' + str(ws.cell(first, 4).value or ""))
        goods = item.get("extra_goods", [])
        if item["template"] == "7. Исполнение требования" and goods:
            for col, label in enumerate(("Дополнительный товар/услуга", "Стоимость, руб.", "Количество"), 6):
                cell = ws.cell(start + 1, col, label)
                cell.font = Font(name="Arial", size=14, bold=True)
                cell.alignment = Alignment(wrap_text=True, vertical="center")
            for position, good in enumerate(goods, start=start + 2):
                bottom = max(bottom, position)
                for col, value in enumerate((good["name"], good["price"], good["quantity"]), 6):
                    cell = ws.cell(position, col, value)
                    cell.font = Font(name="Arial", size=14)
                    cell.alignment = Alignment(wrap_text=True, vertical="center")
                ws.row_dimensions[position].height = max(ws.row_dimensions[position].height or 0, 25)
            first = start + 2
            last = first + len(goods) - 1
            ws.cell(offset + 6, 3, f"=C{offset+4}*C{offset+5}+SUMPRODUCT(G{first}:G{last},H{first}:H{last})")
        start = bottom + 5  # четыре пустые строки между таблицами
    ws.freeze_panes = "C3"
    book.calculation.fullCalcOnLoad = True
    book.calculation.calcMode = "auto"
    output = BytesIO()
    minimum_font(book)
    book.save(output)
    return output.getvalue()
