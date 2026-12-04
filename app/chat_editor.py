"""Инструменты редактирования: рабочие версии и журнал в пределах одной беседы."""
from __future__ import annotations

import fcntl
import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory

from app import doc_edit, garant_rtf, document_sections
from app.contracts import GarantDocumentEdit, GarantFile


def state(root, number):
    _, _, version = doc_edit.current(root, number)
    folder = root / "editor" / str(number)
    items = {}
    if (folder / "items.json").exists():
        items.update(json.loads((folder / "items.json").read_text()))
    confirmed = []
    for receipt in sorted(folder.glob("v*.json")):
        data = json.loads(receipt.read_text())
        if data["version"] <= version:
            confirmed.append(data)
            items.update({ref: {"status": "applied", "version": data["version"]} for ref in data["items"]})
    resolved = {ref for data in confirmed for ref in data.get("resolved_links", [])}
    reviews = [dict(link, reference_id=data["plan_id"]+":"+link["id"])
               for data in confirmed if data.get("plan_id") for link in data.get("link_report", [])
               if link["action"] == "review" and data["plan_id"]+":"+link["id"] not in resolved]
    return {"document_id": number, "version": version, "items": items, "unresolved_links": reviews}


def journals(root):
    available = {doc["n"] for doc in doc_edit.documents(root)}
    return {int(folder.name): state(root, int(folder.name)) for folder in (root / "editor").glob("*")
            if folder.name.isdigit() and int(folder.name) in available}


def execute(root: Path, name: str, args: dict):
    from app import garant_chat as chat

    folder = root / "editor"
    folder.mkdir(exist_ok=True)
    with (folder / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if name == "create_file":
            return chat.render_file(root.name, GarantFile.model_validate(args))
        number = args["document_id"]
        current = state(root, number)
        if name == "edit_status":
            return current
        directory = folder / str(number)
        directory.mkdir(exist_ok=True)
        if name == "track_items":
            items = current["items"]
            for item in args["items"]:
                ref = item["ref"].strip()
                if not ref or item["status"] not in ("pending", "skipped"):
                    raise ValueError("Укажите пункт и его статус.")
                if items.get(ref, {}).get("status") == "applied":
                    raise ValueError(f"{ref}: уже применён.")
                if item["status"] == "skipped" and not item["reason"].strip():
                    raise ValueError(f"{ref}: укажите причину.")
                items[ref] = {"status": item["status"], "reason": item["reason"]}
            chat._write_json(directory / "items.json", items)
            return {"updated": len(args["items"])}
        if args["version"] != current["version"]:
            raise ValueError(f"Текущая версия {current['version']}. Проверьте уже выполненные изменения.")
        if name in ("apply_changes", "replace_section", "insert_table_row", "set_links"):
            refs = args["items"]
            if not refs or not all(ref.strip() for ref in refs):
                raise ValueError("Укажите обозначения обрабатываемых пунктов.")
            if any(current["items"].get(ref, {}).get("status") == "applied" for ref in refs):
                raise ValueError("Один из пунктов уже применён. Проверьте журнал.")
            version = current["version"] + 1
            receipt = {"version": version, "items": refs, "operations": len(args.get("changes", [name]))}
            chat._write_json(directory / f"v{version:08d}.json", receipt)
            if name == "apply_changes":
                edits = [GarantDocumentEdit(document_id=number, version=current["version"], **edit)
                         for edit in args["changes"]]
                doc_edit.apply(root, edits)
            elif name == "set_links":
                _, source, _ = doc_edit.current(root,number)
                reviews = {}
                for old_receipt in directory.glob("v*.json"):
                    content = json.loads(old_receipt.read_text())
                    if content.get("plan_id"):
                        for link in content.get("link_report",[]):
                            reviews[content["plan_id"]+":"+link["id"]] = link
                resolved = [e["source_review"] for e in args["changes"] if e["source_review"]]
                if any(ref not in reviews for ref in resolved):
                    raise ValueError("Неизвестный id отложенной ссылки.")
                doc_edit.set_links(source, root / "docs" / f"{number:02d}_v{version:04d}.docx", args["changes"])
                receipt["resolved_links"] = list(dict.fromkeys(resolved))
                chat._write_json(directory / f"v{version:08d}.json",receipt)
            elif name == "replace_section":
                receipt.update(document_sections.replace(root, args, root / "docs" / f"{number:02d}_v{version:04d}.docx"))
                chat._write_json(directory / f"v{version:08d}.json", receipt)
            else:
                _, source, _ = doc_edit.current(root, number)
                doc_edit.insert_table_row(source, root / "docs" / f"{number:02d}_v{version:04d}.docx", args)
            return receipt
        if name != "export_document":
            raise ValueError("Неизвестный инструмент.")
        pending = [ref for ref, item in current["items"].items() if item["status"] == "pending"]
        if pending and not args.get("draft"):
            raise ValueError("Остались непроверенные пункты: " + ", ".join(pending))
        info, source, version = doc_edit.current(root, number)
        output = root / "files"
        output.mkdir(exist_ok=True)
        stem = chat._safe_name(Path(info["name"]).stem)
        fmt = args["format"]
        if fmt not in ("pdf", "docx"):
            raise ValueError("Выберите pdf или docx.")
        sources = []
        if args["include_original"] and version:
            original = root / "docs" / f"{number:02d}.docx"
            if number > garant_rtf.OFFSET and fmt == "pdf" and source.suffix == ".pdf":
                original = original.with_suffix(".rtf")
            sources.append((original, "оригинал"))
        sources.append((source, ("черновик " if args.get("draft") else "") + f"версия {version}"))
        files = []
        with TemporaryDirectory(dir=output) as tmp:
            for src, label in sources:
                target = Path(tmp) / f"{stem} — {label}.{fmt}"
                if src.suffix == ".pdf" and fmt != "pdf":
                    raise ValueError("После переноса раздела доступен PDF.")
                if fmt == "pdf" and src.suffix != ".pdf":
                    garant_rtf.convert(src, target)
                else:
                    shutil.copyfile(src, target)
                files.append(target)
            for path in files:
                path.replace(output / path.name)
        result = {"version": version, "files": [p.name for p in files]}
        reports = list(directory.glob("v*.json"))
        resolved = {ref for path in reports for ref in json.loads(path.read_text()).get("resolved_links", [])}
        reviews = []
        for path in sorted(reports):
            record = json.loads(path.read_text())
            if record.get("plan_id"):
                reviews.extend(f"{record['plan_id']}:{entry['id']} — {entry['text']} — {entry['reason']}"
                               for entry in record.get("link_report",[]) if entry["action"] == "review"
                               and record["plan_id"]+":"+entry["id"] not in resolved)
            else:
                reviews.extend(record.get("links_for_review", []))
        if reviews:
            name = f"Ссылки для проверки — {stem} — версия {version}.md"
            target = output / name
            with TemporaryDirectory(dir=output) as temp:
                temp_path = Path(temp)/name
                temp_path.write_text("# Ссылки для проверки\n\nЭти фрагменты оставлены обычным текстом: соответствие прежнему адресу требует проверки.\n\n" +
                                     "\n".join("- " + " ".join(line.split()) for line in dict.fromkeys(reviews)))
                temp_path.replace(target)
            result["files"].append(name)
            result["links_for_review"] = len(set(reviews))
        return result
