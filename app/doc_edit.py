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
    for path in folder.glob(f"{number:02d}_v*.*"):
        match = re.fullmatch(rf"{number:02d}_v(\d+)\.(?:docx|pdf)", path.name)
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


def blocks_from_elements(elements, document):
    for element in elements:
        if isinstance(element, Paragraph):
            yield element
        elif isinstance(element, Table):
            seen = set()
            for row in element.rows:
                for cell in row.cells:
                    if cell._tc not in seen:
                        seen.add(cell._tc)
                        yield from blocks(cell)


def read(root: Path, number: int, query: str = "", start: int = 1) -> dict:
    doc, path, version = current(root, number)
    if number > garant_rtf.OFFSET and not query.strip():
        raise ValueError("Для акта ГАРАНТа укажите query: слова из изменяемого пункта или его номер.")
    if path.suffix == ".pdf":
        import pymupdf
        with pymupdf.open(path) as pdf:
            return {"document_id": number, "version": version, "pages": len(pdf),
                    "matches": [{"page": p.number + 1, "text": line}
                                for p in pdf for line in p.get_text().splitlines()
                                if query.casefold() in line.casefold()][:40]}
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
            if text and start == -1 and old == paragraph.text:
                # Полная новая редакция исключила текст ссылки. Сохранить её
                # позицию до проверки остальных ссылок и оформления.
                affected.append((part, text, left, right))
                continue
            if (not text or left < first or right > last or start < cursor
                    or new.count(text) != 1):
                point = re.match(r"^\s*(\d+(?:\.\d+)*)\.", paragraph.text)
                where = f"Пункт {point.group(1)}: " if point else ""
                raise ValueError(where + f"уточните, где сохранить ссылку «{text}».")
            groups.append((affected, new[cursor:start], part))
            affected = []
            cursor = start + len(text)
            continue
        if any(child.tag not in allowed and not (
                child.tag == qn("w:br") and child.get(qn("w:type"), "textWrapping") == "textWrapping"
                and not child.get(qn("w:clear"))) for child in part._r):
            raise ValueError("В выбранном месте есть сложное оформление Word; автоматически изменить его нельзя.")
        affected.append((part, text, left, right))
    groups.append((affected, new[cursor:], None))
    previous_link = None
    for runs, replacement, next_link in groups:
        for index, (run, text, left, right) in enumerate(runs):
            before = text[:max(0, first - left)]
            after = text[max(0, last - left):] if last < right else ""
            if isinstance(run, Hyperlink):
                link = run._hyperlink
                if index == 0 and replacement:
                    link.addprevious(paragraph.add_run(replacement)._r)
                link.getparent().remove(link)
            else:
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
    if source.suffix != ".docx":
        raise ValueError("Текущая версия в PDF. Для точечной правки Word используйте версию до переноса раздела.")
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
            run = Paragraph(node, p._parent).add_run(edit.new_text)
            sample_properties = next((r._r.rPr for r in p.runs if r.text.strip() and r._r.rPr is not None), None)
            if sample_properties is not None:
                run._r.insert(0, deepcopy(sample_properties))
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


def table_rows(source, number, start=1):
    if source.suffix != ".docx":
        raise ValueError("Для редактирования таблицы нужна рабочая версия Word.")
    tables = Document(source).tables
    if not 1 <= number <= len(tables):
        raise ValueError(f"В документе таблиц: {len(tables)}.")
    rows = tables[number-1].rows
    return {"tables":len(tables), "rows":len(rows), "sample":[
        {"row":i,"values":[c.text for c in row.cells]} for i,row in enumerate(rows,1)
        if max(1,start) <= i < max(1,start)+12]}


def insert_table_row(source, target, args):
    if source.suffix != ".docx":
        raise ValueError("Сначала внесите правки в таблицу рабочей версии Word.")
    doc = Document(source)
    t, r = args["table"], args["row"]
    if not 1 <= t <= len(doc.tables) or not 1 <= r <= len(doc.tables[t-1].rows):
        raise ValueError("Таблица или строка не найдена.")
    table = doc.tables[t-1]
    row = table.rows[r-1]
    if [c.text for c in row.cells] != args["expected_cells"]:
        raise ValueError("Содержимое опорной строки изменилось.")
    if len(args["values"]) != len(row._tr.tc_lst) or any(
            cell.tcPr is not None and cell.tcPr.vMerge is not None for cell in row._tr.tc_lst):
        raise ValueError("Выберите простую строку подходящей ширины без вертикального объединения.")
    copied = deepcopy(row._tr)
    if args["position"] == "before":
        row._tr.addprevious(copied)
    elif args["position"] == "after":
        row._tr.addnext(copied)
    else:
        raise ValueError("Укажите before или after.")
    for cell,value in zip(copied.tc_lst,args["values"]):
        original = cell.p_lst[0]
        props = deepcopy(original.pPr)
        style = next((deepcopy(r.rPr) for r in original.r_lst if r.rPr is not None), None)
        cell.clear_content()
        para = cell.add_p()
        if props is not None:
            para.append(props)
        run = Paragraph(para,table).add_run(value)
        if style is not None:
            run._r.insert(0,style)
    if copied.trPr is not None:
        for tag in copied.trPr.findall(qn("w:tblHeader")):
            copied.trPr.remove(tag)
    temp = target.with_suffix(".tmp")
    try:
        doc.save(temp)
        temp.replace(target)
    finally:
        temp.unlink(missing_ok=True)


def set_links(source, target, changes):
    """Точные диапазоны слов и адреса определяет агент. Соседние OOXML-узлы сохраняются."""
    from docx.text.run import Run
    from docx.opc.constants import RELATIONSHIP_TYPE as RT
    if source.suffix != ".docx":
        raise ValueError("Для редактирования ссылок нужна версия Word.")
    doc = Document(source)
    paragraphs = list(blocks(doc))
    for edit in changes:
        block = edit["block_id"]
        if not 1 <= block <= len(paragraphs):
            raise ValueError("Неизвестный абзац.")
        p = paragraphs[block-1]
        if p.text != edit["expected_text"]:
            raise ValueError("Текст изменился. Прочитайте абзац заново.")
        word = edit["text"]
        start = -1
        if not word or edit["occurrence"] < 1:
            raise ValueError("Укажите текст ссылки и положительный номер вхождения.")
        for _ in range(edit["occurrence"]):
            start = p.text.find(word, start+1)
            if start == -1:
                raise ValueError("Указанный текст не найден.")
        end = start+len(word)
        parts = []
        offset = 0
        for part in p.iter_inner_content():
            text = part.text
            left, right = offset, offset+len(text)
            offset = right
            if right <= start or left >= end:
                continue
            if isinstance(part, Hyperlink):
                if left < start or right > end:
                    raise ValueError("Диапазон пересекает часть существующей ссылки.")
            elif any(node.tag not in {qn("w:rPr"),qn("w:t"),qn("w:br"),qn("w:tab")} for node in part._r):
                raise ValueError("В выбранных словах есть нетекстовый объект.")
            parts.append((part,left,right,text))
        if not parts:
            raise ValueError("Нет текстового диапазона.")
        first,left,_,text = parts[0]
        anchor = first._hyperlink if isinstance(first,Hyperlink) else first._r
        def run_node(value, sample):
            el = OxmlElement("w:r")
            if sample is not None:
                el.append(deepcopy(sample))
            Run(el,p).text = value
            return el
        def properties(part):
            runs = part.runs if isinstance(part,Hyperlink) else [part]
            return runs[0]._r.rPr if runs else None
        before = text[:max(0,start-left)]
        if before:
            anchor.addprevious(run_node(before,properties(first)))
        replacement = run_node(word,properties(first))
        if edit["action"] == "set":
            if not edit["address"] and not edit["anchor"]:
                raise ValueError("Не указан адрес или внутренняя закладка.")
            bookmark_names = {m.get(qn("w:name")) for m in doc._element.xpath(".//w:bookmarkStart")}
            if edit["anchor"] and not edit["address"] and edit["anchor"] not in bookmark_names:
                raise ValueError("Внутренняя цель не найдена в документе.")
            h = OxmlElement("w:hyperlink")
            if edit["address"]:
                h.set(qn("r:id"),doc.part.relate_to(edit["address"],RT.HYPERLINK,is_external=True))
            if edit["anchor"]:
                h.set(qn("w:anchor"),edit["anchor"])
            # Новая ссылка наследует оформление ссылок этого документа.
            if not isinstance(first,Hyperlink):
                sample = next((h.runs[0]._r.rPr for para in paragraphs for h in para.hyperlinks
                               if h.runs and h.runs[0]._r.rPr is not None),None)
                if sample is not None:
                    if replacement.rPr is not None:
                        replacement.remove(replacement.rPr)
                    replacement.insert(0,deepcopy(sample))
            h.append(replacement)
            anchor.addprevious(h)
        elif edit["action"] == "remove":
            anchor.addprevious(replacement)
        else:
            raise ValueError("Выберите set или remove.")
        last,ll,rr,lasttext = parts[-1]
        after = lasttext[max(0,end-ll):]
        if after:
            anchor.addprevious(run_node(after,properties(last)))
        for part,_,_,_ in parts:
            el = part._hyperlink if isinstance(part,Hyperlink) else part._r
            el.getparent().remove(el)
    temp = target.with_suffix(".tmp")
    try:
        doc.save(temp)
        temp.replace(target)
    finally:
        temp.unlink(missing_ok=True)
