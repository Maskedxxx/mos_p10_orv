"""Чтение и точечные правки копий Word в одной беседе Гарант-помощника."""
from __future__ import annotations

import json
import re
from copy import deepcopy
from pathlib import Path

from app import garant_rtf
from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.table import Table
from docx.text.hyperlink import Hyperlink
from docx.text.paragraph import Paragraph


def documents(root: Path) -> list[dict]:
    info = json.loads((root / "chat.json").read_text(encoding="utf-8"))
    return [d for d in info.get("documents", []) if d.get("name", "").lower().endswith(".docx")] + garant_rtf.imports(root)


def current(root: Path, number: int) -> tuple[dict, Path, int]:
    doc = next((d for d in documents(root) if d["n"] == number), None)
    if doc is None:
        raise ValueError("Word-документ не найден среди вложений этой беседы.")
    folder = root / "docs"
    versions = []
    for path in folder.glob(f"{number:02d}_v*.docx"):
        match = re.fullmatch(rf"{number:02d}_v(\d+)\.docx", path.name)
        if match:
            versions.append((int(match.group(1)), path))
    version, path = max(versions, default=(0, folder / f"{number:02d}.docx"))
    if path.resolve().parent != folder.resolve() or not path.is_file():
        raise ValueError("Файл документа недоступен.")
    return doc, path, version


def blocks(container):
    """Абзацы документа и таблиц в порядке появления; объединённые ячейки — один раз."""
    for item in container.iter_inner_content():
        if isinstance(item, Paragraph):
            yield item
        elif isinstance(item, Table):
            seen = set()
            for row in item.rows:
                for cell in row.cells:
                    if cell._tc in seen:
                        continue
                    seen.add(cell._tc)
                    yield from blocks(cell)


def read(root: Path, number: int, query: str = "", start: int = 1) -> dict:
    doc, path, version = current(root, number)
    if number > garant_rtf.OFFSET and not query.strip():
        raise ValueError("Для акта ГАРАНТа укажите query: слова из изменяемого пункта или его номер.")
    items = list(blocks(Document(str(path))))
    if query:
        selected = [(i, p.text) for i, p in enumerate(items, 1) if query.casefold() in p.text.casefold()]
    else:
        selected = [(i, p.text) for i, p in enumerate(items, 1) if i >= max(start, 1)]
    selected = selected[:40]
    return {"document_id": number, "name": doc["name"], "version": version,
            "blocks": [{"block_id": i, "text": text} for i, text in selected],
            "next_start": selected[-1][0] + 1 if not query and selected and selected[-1][0] < len(items) else None,
            "truncated_matches": bool(query and len(selected) == 40)}


def _replace(paragraph: Paragraph, old: str, new: str) -> None:
    if not old or paragraph.text.count(old) != 1:
        raise ValueError("Фрагмент не найден или повторяется в этом абзаце; уточните место.")
    first = paragraph.text.index(old)
    last = first + len(old)
    allowed = {qn("w:rPr"), qn("w:t")}
    position = 0
    affected = []
    groups = []
    cursor = 0
    for part in paragraph.iter_inner_content():
        text = part.text
        left, right = position, position + len(text)
        position = right
        if right <= first or left >= last:
            continue
        if isinstance(part, Hyperlink):
            start = new.find(text)
            if (not text or left < first or right > last or start < cursor
                    or new.count(text) != 1):
                point = re.match(r"^\s*(\d+(?:\.\d+)*)\.", paragraph.text)
                where = f"Пункт {point.group(1)}: " if point else ""
                raise ValueError(where + f"уточните, где сохранить ссылку «{text}».")
            groups.append((affected, new[cursor:start], part))
            affected = []
            cursor = start + len(text)
            continue
        if any(child.tag not in allowed for child in part._r):
            raise ValueError("В выбранном месте есть сложное оформление Word; автоматически изменить его нельзя.")
        affected.append((part, text, left, right))
    groups.append((affected, new[cursor:], None))
    previous_link = None
    for runs, replacement, next_link in groups:
        for index, (run, text, left, right) in enumerate(runs):
            before = text[:max(0, first - left)]
            after = text[max(0, last - left):] if last < right else ""
            run.text = before + (replacement if index == 0 else "") + after
        if not runs and replacement:
            node = paragraph.add_run(replacement)._r
            if next_link is not None:
                next_link._hyperlink.addprevious(node)
            else:
                previous_link._hyperlink.addnext(node)
        previous_link = next_link


def apply(root: Path, edits: list) -> tuple[Path, int, str, list[dict]]:
    if not edits:
        raise ValueError("Нет правок для применения.")
    numbers = {e.document_id for e in edits}
    versions = {e.version for e in edits}
    if len(numbers) != 1 or len(versions) != 1:
        raise ValueError("За один раз можно изменить только одну версию одного документа.")
    number = next(iter(numbers))
    info, source, version = current(root, number)
    if version != next(iter(versions)):
        raise ValueError("Версия документа изменилась. Прочитайте документ заново и повторите правку.")
    document = Document(str(source))
    paragraphs = list(blocks(document))
    seen = set()
    changes = []
    for edit in sorted(edits, key=lambda item: item.action != "insert_after"):
        if edit.block_id < 1 or edit.block_id > len(paragraphs):
            raise ValueError("Указанный фрагмент документа не найден.")
        key = (edit.block_id, edit.action == "insert_after")
        if key in seen:
            raise ValueError("Для одного абзаца объедините изменения в одну правку.")
        seen.add(key)
        p = paragraphs[edit.block_id - 1]
        if p.text != edit.expected_text:
            raise ValueError("Текст документа изменился. Прочитайте его заново и повторите правку.")
        if edit.action == "insert_after":
            if not edit.new_text.strip():
                raise ValueError("Не указан добавляемый текст.")
            node = OxmlElement("w:p")
            if p._p.pPr is not None:
                properties = deepcopy(p._p.pPr)
                section = properties.find(qn("w:sectPr"))
                if section is not None:
                    properties.remove(section)
                node.append(properties)
            p._p.addnext(node)
            Paragraph(node, p._parent).add_run(edit.new_text)
            changes.append({"before": "", "after": edit.new_text})
        else:
            if edit.action == "replace" and not edit.new_text:
                raise ValueError("Не указан новый текст для замены.")
            new = "" if edit.action == "delete" else edit.new_text
            _replace(p, edit.old_text, new)
            changes.append({"before": edit.old_text, "after": new})
    next_version = version + 1
    target = root / "docs" / f"{number:02d}_v{next_version:04d}.docx"
    temp = target.with_suffix(".tmp")
    try:
        document.save(str(temp))
        temp.replace(target)
    finally:
        temp.unlink(missing_ok=True)
    return target, next_version, info["name"], changes
