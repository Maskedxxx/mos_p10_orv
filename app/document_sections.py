"""Перенос готового раздела между документами с сохранением PDF-вёрстки."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import pymupdf as pdf

from app import doc_edit, garant_rtf


def document_pdf(root, number):
    if type(number) is not int or number < 1:
        raise ValueError("Неверный номер документа.")
    uploaded = json.loads((root / "chat.json").read_text()).get("documents", [])
    if any(d["n"] == number and d["name"].lower().endswith(".pdf") for d in uploaded):
        return root / "docs" / f"{number:02d}.pdf"
    _, source, version = doc_edit.current(root, number)
    if source.suffix == ".pdf":
        return source
    if number > garant_rtf.OFFSET and not version:
        source = source.with_suffix(".rtf")
    cache = root / "editor" / str(number) / f"preview-{version}.pdf"
    if not cache.is_file():
        cache.parent.mkdir(parents=True, exist_ok=True)
        garant_rtf.convert(source, cache)
    return cache


def inspect(root, number, page):
    with pdf.open(document_pdf(root, number)) as document:
        if not 1 <= page <= len(document):
            raise ValueError(f"В документе {len(document)} страниц.")
        p = document[page-1]
        lines = [(line["bbox"], "".join(s["text"] for s in line["spans"]))
                 for block in p.get_text("dict", flags=pdf.TEXTFLAGS_DICT & ~pdf.TEXT_PRESERVE_IMAGES)["blocks"]
                 for line in block.get("lines", [])]
        return {"pages":len(document), "page":page, "height":p.rect.height,
                "lines":[{"top":round(b[1], 2), "bottom":round(b[3], 2), "text":t}
                         for b,t in lines if t.strip()]}


def position(doc, point):
    n, y = point["page"] - 1, point["y"]
    if not 0 <= n < len(doc):
        raise ValueError("Страница за границей документа.")
    if y == -1:
        y = doc[n].rect.height
    if not 0 <= y <= doc[n].rect.height:
        raise ValueError("Координата за границей страницы.")
    if any(w[1]+0.5 < y < w[3]-0.5 for w in doc[n].get_text("words")):
        raise ValueError("Граница пересекает текст. Выберите промежуток между строками.")
    return n, y


def word_outline(root, number, start, count):
    from docx import Document
    from docx.table import Table
    _, source, version = doc_edit.current(root, number)
    if source.suffix != ".docx":
        raise ValueError("Для этой операции нужен исходник Word.")
    blocks = list(Document(source).iter_inner_content())
    return {"version": version, "total": len(blocks), "blocks": [
        {"id": i, "text": b.text[:110] if not isinstance(b, Table) else "[таблица]",
         "type": "table" if isinstance(b, Table) else "paragraph"}
        for i,b in enumerate(blocks, 1) if start <= i < start + min(200,count)]}


def source_blocks(source, start, end):
    """Извлекаем слова геометрическими строками, а таблицы — сеткой ячеек."""
    from statistics import median
    import re
    from collections import Counter
    body_starts=[line["bbox"][0] for pg in source for block in pg.get_text("dict",flags=0)["blocks"]
                 for line in block.get("lines",[]) if re.match(r"^\d+\.\d+[.]?\s", "".join(
                     span["text"] for span in line["spans"]).lstrip())]
    indent=median(body_starts) if body_starts else None
    sequence = []
    carry = None
    prev_role = None
    for page_no in range(start[0], end[0]+1):
        pg = source[page_no]
        low = start[1] if page_no == start[0] else 0
        high = end[1] if page_no == end[0] else pg.rect.height
        if pg.rotation:
            raise ValueError("Нужен источник с обычной ориентацией страниц.")
        words = [w for w in pg.get_text("words") if low <= (w[1]+w[3])/2 < high]
        if not words:
            if pg.get_image_info():
                raise ValueError("Страница содержит изображение без текстового слоя.")
            continue
        tables = []
        for t in pg.find_tables().tables:
            rect = pdf.Rect(t.bbox)
            if low <= rect.y0 and rect.y1 <= high:
                rows = [[" ".join((c or "").split()) for c in row] for row in t.extract()]
                if any(c is None for row in t.extract() for c in row):
                    raise ValueError("В проектной таблице объединённые ячейки: проверьте структуру.")
                inside = [w for w in words if rect.contains(pdf.Point((w[0]+w[2])/2,(w[1]+w[3])/2))]
                chars = lambda strings: Counter(ch for text in strings for ch in text if not ch.isspace())
                if chars(w[4] for w in inside) != chars(c for row in rows for c in row):
                    raise ValueError("Не удалось подтвердить точность извлечения всех ячеек таблицы.")
                tables.append((rect.y0, "table", rows))
                words = [w for w in words if w not in inside]
        images = []
        for image in pg.get_image_info():
            rect = pdf.Rect(image["bbox"]) & pg.rect
            if rect.is_empty or rect.y1 <= low or rect.y0 >= high:
                continue
            if rect.y0 < low or rect.y1 > high or any(rect.contains(pdf.Point(w[0],w[1])) for w in words):
                raise ValueError("Изображение пересекает текст или границу раздела.")
            images.append((rect.y0,"image",(pg, rect)))
        lines = []
        for w in sorted(words,key=lambda w: (w[1],w[0])):
            if not lines or abs(w[1]-lines[-1][0][1]) > 2:
                lines.append([])
            lines[-1].append(w)
        entries = [(min(w[1] for w in line),"line",sorted(line,key=lambda w:w[0])) for line in lines]
        last_y = None
        for y,kind,data in sorted(entries+tables+images,key=lambda x:x[0]):
            if kind != "line":
                if kind=="table" and sequence and sequence[-1][0]=="table":
                    sequence[-1][1].extend(data)
                else:
                    sequence.append([kind,data])
                carry = prev_role = None
                continue
            text = " ".join(w[4] for w in data)
            if text == str(page_no+1) and (y<pg.rect.height*.08 or y>pg.rect.height*.93):
                continue
            x0,x1=data[0][0],data[-1][2]
            height=median(w[3]-w[1] for w in data)
            gap=last_y is not None and y-last_y > height*1.65
            centered=abs((x0+x1)/2 - pg.rect.width*.54)<pg.rect.width*.055
            if x0>pg.rect.width*.49 and (not centered or (prev_role=="caption" and not gap)):
                role="caption"
            elif re.match(r"^\d+\.\s+\D",text) and centered and (indent is None or abs(x0-indent)>4):
                role="heading"
            elif prev_role=="heading" and centered and not gap and not re.match(r"^\d+[.]",text):
                role="heading"
            elif centered and (prev_role in ("caption","title")) and not re.match(r"^\d+\.",text):
                role="title"
            elif prev_role=="title" and not gap and not re.match(r"^\d+\.",text):
                role="title"
            else:
                role="body"
            begins = bool(re.match(r"^(?:\d+(?:\.\d+)*\.\s|\w{1,4}\s*[=–−-]\s)",text))
            if role=="body" and last_y is not None and x0>pg.rect.width*.18 and (gap or (carry and carry[1].endswith((".",";",":")))):
                begins=True
            if carry is None or role!=prev_role or begins or gap:
                carry=[role,text]
                sequence.append(carry)
            else:
                carry[1]+=(" " if role!="caption" else "\n")+text
            last_y,prev_role=y,role
    return sequence


def prepare(root, args):
    from copy import deepcopy
    from io import BytesIO
    from docx import Document
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.table import Table
    from docx.text.paragraph import Paragraph
    from docx.shared import Pt
    _, path, _ = doc_edit.current(root,args["document_id"])
    if path.suffix != ".docx":
        raise ValueError("Для изменения раздела выберите DOCX.")
    doc=Document(path)
    body=list(doc.iter_inner_content())
    lo, hi=args["first_block"], args["last_block"]
    if not 1<=lo<=hi<=len(body):
        raise ValueError("Границы раздела за пределами исходника.")
    old=body[lo-1:hi]
    if any(b._element.xpath(".//w:sectPr") for b in old):
        raise ValueError("В диапазоне смена параметров страницы. Выберите отдельные разделы.")
    templates={}
    for role,idx in args["templates"].items():
        if not 1<=idx<=len(body):
            raise ValueError("Неизвестный образец оформления.")
        templates[role]=body[idx-1]
    normal=lambda t:" ".join(t.replace("№","N").split()).casefold()
    def new_paragraph(template,text):
        if not isinstance(template,Paragraph):
            raise ValueError("Образцом текста должен быть абзац.")
        el=OxmlElement("w:p")
        if template._p.pPr is not None:
            el.append(deepcopy(template._p.pPr))
        p=Paragraph(el,doc._body)
        if " ".join(template.text.split())==" ".join(text.split()):
            text=template.text
        first, separator, _ = template.text.partition("\n")
        if separator and first and text.startswith(first+" "):
            text=first+"\n"+text[len(first)+1:]
        run=p.add_run(text)
        props=next((r._r.rPr for r in template.runs if r.text.strip()),None)
        if props is not None:
            run._r.insert(0,deepcopy(props))
        return p
    def new_table(table,rows):
        if not isinstance(table,Table):
            raise ValueError("Нужен образец таблицы из исходного Word.")
        el=deepcopy(table._tbl)
        for tr in el.tr_lst: el.remove(tr)
        oldrows=list(table.rows)
        for i,values in enumerate(rows):
            candidates=[r for r in oldrows if len(r._tr.tc_lst)==len(values) and
                        not any(tc.xpath("./w:tcPr/w:vMerge") for tc in r._tr.tc_lst)]
            if not candidates:
                raise ValueError("Число столбцов или объединения не совпадают с таблицей-образцом.")
            def score(r):
                texts=[c.text for c in r.cells]
                return (sum(normal(a)==normal(b) for a,b in zip(texts,values)),
                        sum(bool(a)==bool(b) for a,b in zip(texts,values)),
                        (i==0)==(r._tr is oldrows[0]._tr))
            r=max(candidates,key=score);tr=deepcopy(r._tr)
            for cell,base,text in zip(tr.tc_lst,r._tr.tc_lst,values):
                sample=Paragraph(base.p_lst[0],table)
                cell.clear_content()
                cell.append(new_paragraph(sample,text)._p)
            el.append(tr)
        return Table(el,doc._body)
    rebuilt=[]
    role_hints=[]
    with pdf.open(document_pdf(root,args["source_id"])) as src:
        start,end=[position(src,args[k]) for k in ("source_start","source_end")]
        if start>=end:raise ValueError("Пустой диапазон проекта.")
        for role,value in source_blocks(src,start,end):
            if role=="table":
                rebuilt.append(new_table(templates["table"],value));role_hints.append("table");continue
            if role=="image":
                pg,rect=value
                p=new_paragraph(templates["body"],"")
                width=min(rect.width,(doc.sections[0].page_width-doc.sections[0].left_margin-doc.sections[0].right_margin).pt)
                p.runs[0].add_picture(BytesIO(pg.get_pixmap(matrix=pdf.Matrix(2,2),clip=rect).tobytes()),width=Pt(width))
            else:
                p=new_paragraph(templates["body"],value)
            rebuilt.append(p)
            role_hints.append(role)
    if not rebuilt:raise ValueError("В проектном разделе нет содержимого.")

    return save_plan(root, args, doc, old, rebuilt, role_hints)


def load_plan(root, plan_id, require_current=True):
    import re
    if not re.fullmatch(r"[a-f0-9]{16}", plan_id):
        raise ValueError("Неверный номер плана.")
    folder = root / "editor" / "plans" / plan_id
    info = json.loads((folder / "plan.json").read_text())
    _, source, version = doc_edit.current(root, info["document_id"])
    from hashlib import sha256
    if require_current and (version != info["version"] or sha256(source.read_bytes()).hexdigest() != info["source_hash"]):
        raise ValueError("Рабочая версия изменилась. Подготовьте замену заново.")
    return folder, info, source


def save_plan(root, args, document, old, rebuilt, role_hints):
    import secrets
    from hashlib import sha256
    from docx.oxml.ns import qn
    from docx.table import Table
    _, source, version = doc_edit.current(root, args["document_id"])
    old_paragraphs = list(doc_edit.blocks_from_elements(old, document))
    outside = [p for p in doc_edit.blocks(document) if p._p not in {q._p for q in old_paragraphs}]
    outside_targets = {h.fragment for p in outside for h in p.hyperlinks if h.fragment}
    # Группировка по адресу и надписи сокращает повторения; каждая исходная ссылка учтена.
    groups = {}
    for p in old_paragraphs:
        for index, h in enumerate(p.hyperlinks, 1):
            key = (h.text, h.address, h.fragment)
            entry = groups.setdefault(key, {"text": h.text, "address": h.address, "anchor": h.fragment,
                                            "originals": [], "format_xml": h.runs[0]._r.rPr.xml
                                            if h.runs and h.runs[0]._r.rPr is not None else None})
            entry["originals"].append({"paragraph": p.text, "link_index": index})
    links = [dict(value, id=f"L{i}") for i, value in enumerate(groups.values(), 1)]
    anchors = {}
    for block in old:
        for mark in block._element.xpath(".//w:bookmarkStart"):
            name = mark.get(qn("w:name"))
            parent = mark.getparent()
            while parent is not None and parent.tag != qn("w:p"):
                parent = parent.getparent()
            from docx.text.paragraph import Paragraph
            ptext = Paragraph(parent, document._body).text if parent is not None else ""
            anchors.setdefault(name, {"name": name, "original_text": ptext, "required_by_outside": name in outside_targets})
    anchor = old[0]._element
    for block in rebuilt:
        anchor.addprevious(block._element)
    for block in old:
        block._element.getparent().remove(block._element)
    paragraphs = list(doc_edit.blocks(document))
    inserted_nodes = {p._p for p in doc_edit.blocks_from_elements(rebuilt, document)}
    paragraph_ids = [i for i, p in enumerate(paragraphs, 1) if p._p in inserted_nodes]
    hints = {}
    for block, role in zip(rebuilt, role_hints):
        for para in doc_edit.blocks_from_elements([block], document):
            hints[para._p] = "cell" if role == "table" else role
    role_metadata = {str(i): hints[p._p] for i,p in enumerate(paragraphs,1) if p._p in hints}
    plan_id = secrets.token_hex(8)
    folder = root / "editor" / "plans" / plan_id
    folder.mkdir(parents=True)
    info = {"document_id": args["document_id"], "version": version,
            "source_hash": sha256(source.read_bytes()).hexdigest(), "args": args,
            "paragraph_ids": paragraph_ids, "links": links, "anchors": list(anchors.values()),
            "link_decisions": {}, "anchor_decisions": {}, "role_hints": role_metadata}
    document.save(folder / "draft.docx")
    from app.garant_chat import _write_json
    _write_json(folder / "plan.json", info)
    return {"plan_id": plan_id, "paragraphs": len(paragraph_ids), "link_groups": len(links),
            "links": sum(len(e["originals"]) for e in links), "anchors": len(anchors),
            "status": "Подготовлен проект замены. Рабочий документ ещё не изменён. Прочитайте содержимое и ссылки через inspect_section."}


def inspect_plan(root, args):
    from docx import Document
    folder, info, _ = load_plan(root, args["plan_id"], require_current=False)
    start = args["start"]
    if start < 1 or not 1 <= args["count"] <= 40:
        raise ValueError("Укажите начало и размер страницы 1–40.")
    if args["view"] == "content":
        paras = list(doc_edit.blocks(Document(folder / "draft.docx")))
        values = [{"block_id": i, "text": paras[i-1].text,
                   "style": paras[i-1].style.style_id if paras[i-1].style else "",
                   "alignment": str(paras[i-1].alignment), "source_layout_hint": info.get("role_hints", {}).get(str(i))} for i in info["paragraph_ids"]]
    elif args["view"] == "links":
        values = [dict({k:v for k,v in x.items() if k != "format_xml"},
                       decision=info["link_decisions"].get(x["id"])) for x in info["links"]]
    elif args["view"] == "anchors":
        names = {x["anchor"] for x in info["links"] if x["anchor"]}
        values = [dict(x, decision=info["anchor_decisions"].get(x["name"]))
                  for x in info["anchors"] if x["name"] in names or x["required_by_outside"]]
    else:
        raise ValueError("Выберите content, links или anchors.")
    return {"total": len(values), "entries": values[start-1:start-1+args["count"]],
            "next_start": start+args["count"] if start-1+args["count"] < len(values) else None}


def update_plan(root, args):
    """Сохраняет решения модели; все диапазоны проверяются до публикации DOCX."""
    from docx import Document
    from copy import deepcopy
    from app.garant_chat import _write_json
    folder, info, source = load_plan(root, args["plan_id"])
    doc = Document(folder / "draft.docx")
    paragraphs = list(doc_edit.blocks(doc))
    original = list(Document(source).iter_inner_content())
    for item in args["paragraphs"]:
        ident = item["block_id"]
        if ident not in info["paragraph_ids"]:
            raise ValueError("Изменять можно только абзацы подготавливаемого раздела.")
        p = paragraphs[ident-1]
        if p.text != item["expected_text"]:
            raise ValueError("Исходный текст абзаца проекта не совпал.")
        template_id = item["template_block"]
        if not 1 <= template_id <= len(original):
            raise ValueError("Неизвестный образец оформления.")
        from docx.text.paragraph import Paragraph
        sample = original[template_id-1]
        if not isinstance(sample, Paragraph):
            raise ValueError("Образцом абзаца должен быть абзац.")
        if p._p.pPr is not None:
            p._p.remove(p._p.pPr)
        if sample._p.pPr is not None:
            p._p.insert(0, deepcopy(sample._p.pPr))
        p.clear()
        run = p.add_run(item["text"])
        props = next((r._r.rPr for r in sample.runs if r.text.strip()), None)
        if props is not None:
            run._r.insert(0, deepcopy(props))
    valid_links = {x["id"] for x in info["links"]}
    valid_anchors = {x["name"] for x in info["anchors"]}
    for item in args["links"]:
        if item["id"] not in valid_links or item["action"] not in ("keep", "remove", "review"):
            raise ValueError(f"Ссылка {item["id"]}: неизвестный id или action. Используйте id из inspect_section(view=links).")
        if item["action"] != "keep" and not item["reason"].strip():
            raise ValueError("Для удаления или отложения ссылки нужна причина.")
        if item["action"] == "keep" and not item["targets"]:
            raise ValueError("Укажите новое место ссылки.")
        for target in item["targets"]:
            if target["block_id"] not in info["paragraph_ids"]:
                raise ValueError("Ссылка должна находиться внутри нового раздела.")
            text = paragraphs[target["block_id"]-1].text
            if not target["text"] or target["occurrence"] < 1 or text.count(target["text"]) < target["occurrence"]:
                raise ValueError("Указанный текст ссылки не найден в выбранном абзаце.")
        info["link_decisions"][item["id"]] = item
    for item in args["anchors"]:
        if item["name"] not in valid_anchors or item["block_id"] not in info["paragraph_ids"]:
            raise ValueError(f"Закладка {item["name"]}, абзац {item["block_id"]}: имя должно быть из inspect_section(view=anchors), абзац из content. Закладки вне заменяемого раздела переносить не нужно.")
        info["anchor_decisions"][item["name"]] = item["block_id"]
    # Обновление не меняет номера абзацев. Решения по ссылкам повторно валидируются при применении.
    temp = folder / "draft.tmp"
    doc.save(temp)
    temp.replace(folder / "draft.docx")
    _write_json(folder / "plan.json", info)
    missing = [x["id"] for x in info["links"] if x["id"] not in info["link_decisions"]]
    return {"unresolved_links": missing, "status": "План обновлён. Для сохранения версии вызовите replace_section."}


def replace(root, args, output):
    from docx import Document
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from copy import deepcopy
    folder, info, source = load_plan(root, args["plan_id"])
    if info["document_id"] != args["document_id"] or info["version"] != args["version"]:
        raise ValueError("План относится к другой версии документа.")
    missing = [x["id"] for x in info["links"] if x["id"] not in info["link_decisions"]]
    if missing:
        raise ValueError("Сначала примите решения по ссылкам: " + ", ".join(missing))
    doc = Document(folder / "draft.docx")
    base = Document(source)
    paragraphs = list(doc_edit.blocks(doc))
    old_args = info["args"]
    original = list(base.iter_inner_content())
    selected = original[old_args["first_block"]-1:old_args["last_block"]]
    outside = original[:old_args["first_block"]-1] + original[old_args["last_block"]:]
    required = {h.get(qn("w:anchor")) for b in outside for h in b._element.xpath(".//w:hyperlink")}
    for link in info["links"]:
        if info["link_decisions"][link["id"]]["action"] == "keep" and link["anchor"] and not link["address"]:
            required.add(link["anchor"])
    old_anchors = {x["name"] for x in info["anchors"]}
    missing_anchors = (required & old_anchors) - set(info["anchor_decisions"])
    if missing_anchors:
        raise ValueError("Укажите новое место закладок: " + ", ".join(sorted(missing_anchors)))
    used_ids = [int(x.get(qn("w:id"))) for x in doc._element.xpath(".//w:bookmarkStart") if x.get(qn("w:id"), "").isdigit()]
    next_id = max(used_ids, default=0)+1
    for name, block in info["anchor_decisions"].items():
        p = paragraphs[block-1]
        mark = OxmlElement("w:bookmarkStart")
        mark.set(qn("w:name"), name)
        mark.set(qn("w:id"), str(next_id))
        end = OxmlElement("w:bookmarkEnd")
        end.set(qn("w:id"), str(next_id))
        next_id += 1
        pos = 1 if p._p.pPr is not None else 0
        p._p.insert(pos, mark)
        p._p.insert(pos+1, end)
    spans = {}
    report = []
    for link in info["links"]:
        decision = info["link_decisions"][link["id"]]
        report.append({"id": link["id"], "originals": len(link["originals"]),
                       "text": link["text"], "address": link["address"] or link["anchor"],
                       "action": decision["action"], "reason": decision["reason"],
                       "targets": decision["targets"] if decision["action"] == "keep" else []})
        if decision["action"] != "keep":
            continue
        for target in decision["targets"]:
            p = paragraphs[target["block_id"]-1]
            text, offset = p.text, -1
            for _ in range(target["occurrence"]):
                offset = text.find(target["text"], offset+1)
            if offset < 0:
                raise ValueError("Текст ссылки после изменения плана не совпал.")
            spans.setdefault(target["block_id"], []).append((offset, offset+len(target["text"]), link))
    for block, ranges in spans.items():
        p = paragraphs[block-1]
        text = p.text
        ranges.sort(key=lambda x:x[0])
        if any(a[1] > b[0] for a,b in zip(ranges, ranges[1:])):
            raise ValueError("Диапазоны двух ссылок пересекаются.")
        for run in list(p.runs):
            p._p.remove(run._r)
        # Для добавляемых слов используем оформление существующего абзаца.
        old_p = list(doc_edit.blocks(Document(folder / "draft.docx")))[block-1]
        props = next((deepcopy(r._r.rPr) for r in old_p.runs if r._r.rPr is not None), None)
        def run_for(value, parent, link_properties=None):
            run = p.add_run(value)
            selected_properties = link_properties if link_properties is not None else props
            if selected_properties is not None:
                run._r.insert(0, deepcopy(selected_properties))
            if parent is not None:
                parent.append(run._r)
        previous = 0
        for left,right,link in ranges:
            run_for(text[previous:left], None)
            h = OxmlElement("w:hyperlink")
            if link["address"]:
                from docx.opc.constants import RELATIONSHIP_TYPE as RT
                h.set(qn("r:id"), doc.part.relate_to(link["address"], RT.HYPERLINK, is_external=True))
            if link["anchor"]:
                h.set(qn("w:anchor"), link["anchor"])
            from docx.oxml import parse_xml
            link_properties = parse_xml(link["format_xml"]) if link.get("format_xml") else None
            run_for(text[left:right], h, link_properties)
            p._p.append(h)
            previous = right
        run_for(text[previous:], None)
    # Область вне выбранного раздела должна сохранить все XML-элементы.
    final = list(doc.iter_inner_content())
    prefix = old_args["first_block"]-1
    suffix = len(original)-old_args["last_block"]
    if any(a._element.xml != b._element.xml for a,b in zip(original[:prefix],final[:prefix])) or (
            suffix and any(a._element.xml != b._element.xml for a,b in zip(original[-suffix:],final[-suffix:]))):
        raise ValueError("Проверка неизменяемой части документа не прошла.")
    reviews = [f"{r['text']} — {r['reason']} ({r['address']})" for r in report if r["action"] == "review"]
    with TemporaryDirectory(dir=output.parent) as tmp:
        target = Path(tmp)/"version.docx"
        doc.save(target)
        # Сохранённый файл должен открываться до публикации новой версии.
        Document(target)
        target.replace(output)
    return {"plan_id": args["plan_id"], "link_report": report, "links_for_review": reviews,
            "verified_original_link_occurrences": sum(r["originals"] for r in report)}
