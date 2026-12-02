"""MCP: чтение документов только текущей беседы. Изменения применяет сервис после ответа модели."""
from __future__ import annotations
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import doc_edit, garant_rtf

TOOLS = [
    {"name": "prepare_garant_act", "description": "Получить полный акт ГАРАНТа в RTF для точечных правок и выдачи PDF. Одна выгрузка на акт в беседе. Возвращает document_id для read_document.",
     "inputSchema": {"type": "object", "properties": {"topic": {"type": "integer", "minimum": 1}},
                     "required": ["topic"], "additionalProperties": False}},
    {"name": "list_documents", "description": "Список приложенных Word-документов этой беседы: номер, имя и текущая версия. Другие форматы не редактируются.",
     "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False}},
    {"name": "read_document", "description": "Читать текущую версию Word по абзацам и ячейкам таблиц. Вернёт номер документа, версию, номера блоков и точный текст; query ищет по тексту, иначе читает с start по 40 блоков. Перед правкой прочитай нужные места и используй точные данные ответа.",
     "inputSchema": {"type": "object", "properties": {
         "document_id": {"type": "integer", "minimum": 1, "description": "Номер Word-документа из list_documents."},
         "query": {"type": "string", "description": "Текст для поиска; пустая строка читает подряд."},
         "start": {"type": "integer", "minimum": 1, "description": "Номер начального блока при последовательном чтении."}},
         "required": ["document_id"], "additionalProperties": False}}
]


def call(name: str, args: dict):
    root = Path(os.environ["P10_CHAT_DIR"]).resolve()
    if name == "prepare_garant_act":
        return garant_rtf.prepare(root, args["topic"])
    if name == "list_documents":
        items = []
        for d in doc_edit.documents(root):
            _, _, version = doc_edit.current(root, d["n"])
            items.append({"document_id": d["n"], "name": d["name"], "version": version})
        return items
    if name == "read_document":
        return doc_edit.read(root, int(args["document_id"]), str(args.get("query") or ""), int(args.get("start") or 1))
    raise ValueError("Неизвестный инструмент.")


def handle(message: dict):
    method, ident = message.get("method"), message.get("id")
    if ident is None:
        return None
    if method == "initialize":
        result = {"protocolVersion": (message.get("params") or {}).get("protocolVersion", "2025-11-25"),
                  "capabilities": {"tools": {}}, "serverInfo": {"name": "p10doc", "version": "1.0"}}
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": TOOLS}
    elif method == "tools/call":
        try:
            params = message.get("params") or {}
            text = json.dumps(call(params.get("name", ""), params.get("arguments") or {}), ensure_ascii=False)
            result = {"content": [{"type": "text", "text": text}], "isError": False}
        except Exception as error:
            result = {"content": [{"type": "text", "text": str(error)}], "isError": True}
    else:
        return {"jsonrpc": "2.0", "id": ident, "error": {"code": -32601, "message": "нет метода"}}
    return {"jsonrpc": "2.0", "id": ident, "result": result}


def main():
    for line in sys.stdin:
        try:
            result = handle(json.loads(line))
            if result is not None:
                print(json.dumps(result, ensure_ascii=False), flush=True)
        except (ValueError, TypeError):
            print("invalid request", file=sys.stderr, flush=True)


if __name__ == "__main__":
    main()
