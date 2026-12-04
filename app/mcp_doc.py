"""MCP: чтение и редактирование документов в пределах текущей беседы."""
from __future__ import annotations
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import doc_edit, garant_rtf, document_sections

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


def object_schema(properties, required=None):
    return {"type": "object", "properties": properties, "required": list(properties) if required is None else required,
            "additionalProperties": False}


def array(schema):
    return {"type": "array", "items": schema, "minItems": 1}


from app.contracts import GarantDocumentEdit, GarantFile
from app import chat_editor
change = GarantDocumentEdit.model_json_schema()
for field in ("version", "document_id"):
    change["properties"].pop(field)
    change["required"].remove(field)
doc = {"document_id": {"type": "integer", "minimum": 1}}
version = {**doc, "version": {"type": "integer", "minimum": 0}}
string = {"type": "string"}
item = object_schema({"ref": string, "status": {"enum": ["pending", "skipped"]}, "reason": string})
integer = {"type":"integer", "minimum":1}
point = object_schema({"page":integer, "y":{"type":"number","description":"Координата от верхнего края, 0 — начало, -1 — нижний край страницы."}})
for name, description, schema in [
    ("inspect_page", "Узнай количество страниц и координаты строк PDF перед выбором границ замены. document_id — номер акта или вложения из контекста. Страницы с 1.", object_schema({**doc, "page":integer})),
    ("inspect_word", "Номера структурных блоков исходного DOCX, включая таблицы. Используй для выбора границ и образцов оформления.", object_schema({**doc, "start":integer,"count":integer})),
    ("prepare_section", "Подготовить замену раздела в копии DOCX без изменения рабочей версии. Исходные текст и таблицы извлекаются из диапазона PDF, оформление берётся из templates — номеров блоков оригинала из inspect_word. first_block/last_block задают заменяемые блоки Word включительно. Вернёт plan_id. Все извлечённые абзацы первоначально оформлены образцом body. Прочитай весь content: назначь настоящим заголовкам и подписям образцы heading/title/caption через paragraphs в update_section. source_layout_hint — подсказка расположения, она может ошибаться: смысл определяет агент. Затем разбери links и anchors. Подготовку можно повторить без сохранения версии.", object_schema({**version, "source_id":integer,"first_block":integer,"last_block":integer,"templates":object_schema({k:integer for k in ("body","heading","title","caption","table")}),"source_start":point,"source_end":point})),
    ("inspect_section", "Читать подготовленный проект. view=content — текст всех абзацев нового раздела с block_id, links — каждая группа исходных ссылок с контекстом и адресом, anchors — внутренние цели. start/count — страницы списка с 1. Изучи все элементы. Скрипт не принимает смысловые решения о переносе ссылок.", object_schema({"plan_id":string,"view":{"enum":["content","links","anchors"]},"start":integer,"count":integer})),
    ("update_section", "Сохранить решения по плану: paragraphs исправляет текст/образец оформления по expected_text; links содержит для каждого id решение keep (точные block_id, text и occurrence нового вхождения), remove (по проекту ссылка исчезла), review (требуется проверка). Причина обязательна для remove/review. anchors — перенести прежнюю закладку name на новый block_id. Номера абзацев плана сохраняются. Передай пустые списки для частей, которые сейчас не меняешь. Рабочий акт остаётся без изменений.", object_schema({
        "plan_id":string,
        "paragraphs":{"type":"array","items":object_schema({"block_id":integer,"expected_text":string,"text":string,"template_block":integer})},
        "links":{"type":"array","items":object_schema({"id":string,"action":{"enum":["keep","remove","review"]},"reason":string,"targets":{"type":"array","items":object_schema({"block_id":integer,"text":string,"occurrence":integer})}})},
        "anchors":{"type":"array","items":object_schema({"name":string,"block_id":integer})}})),
    ("replace_section", "Применить подготовленный и проверенный план к исходной версии DOCX. Все старые ссылки должны иметь решение, цели сохраняемых внутренних переходов — новое место. Результат включает отчёт по каждой группе ссылок. Успех создаёт одну рабочую версию. Ошибка сохраняет прежнюю версию. При links_for_review укажи ограничение пользователю.", object_schema({**version,"plan_id":string,"items":array(string)})),
    ("inspect_links", "Показывает все ссылки Word с номером абзаца, текстом и адресом или внутренней закладкой. start — номер первого абзаца, count — до 40. Сопоставление ссылок решает агент.", object_schema({**doc, "start":integer,"count":integer})),
    ("set_links", "Создать, изменить адрес или убрать кликабельность точного текста в сохранённой версии Word. Текст абзаца и оформление соседних слов сохраняются. address — внешний адрес, anchor — существующая закладка, для remove оба пусты. source_review — id группы в формате plan_id:Lномер из отчёта, если эта команда решает ранее отложенную ссылку; иначе пустая строка.", object_schema({**version,"items":array(string),"changes":array(object_schema({"block_id":integer,"expected_text":string,"text":string,"occurrence":integer,"action":{"enum":["set","remove"]},"address":string,"anchor":string,"source_review":string}))})),
    ("inspect_table", "Показывает строки таблицы Word, их номера и значения ячеек. Нумерация с 1.", object_schema({**doc,"table":integer,"start":integer})),
    ("insert_table_row", "Вставляет строку в таблицу Word с оформлением опорной строки. values — значения физических ячеек. Для проверки места передай expected_cells из inspect_table.", object_schema({**version,"items":array(string),"table":integer,"row":integer,"position":{"enum":["before","after"]},"expected_cells":array(string),"values":array(string)})),
    ("track_items", "Учёт составного задания: зарегистрируй содержательные пункты изменений и их статус pending до начала работы; поиск, проверку и выгрузку файлов учитывать здесь не нужно; skipped — с причиной. Для нового поручения используй самостоятельные обозначения.", object_schema({**doc, "items": array(item)})),
    ("edit_status", "Показывает рабочую версию, журнал пунктов и unresolved_links — ещё не решённые ссылки с reference_id для set_links.", object_schema(doc)),
    ("apply_changes", "Применяет независимую правку или одну взаимосвязанную группу к рабочей версии. items — обозначения выполненных пунктов, changes — команды по прочитанным блокам. Возвращает подтверждённую версию. Ошибка оставляет группу без изменений. После вставки номера последующих блоков могут сместиться.", object_schema({**version, "items": array(string), "changes": array(change)})),
    ("export_document", "Выдать готовую версию. include_original добавляет исходник. draft=true только по просьбе выдать черновик. Для редакции акта ГАРАНТа выдавай оригинал и результат в PDF, если пользователь не попросил иначе. Для прикрепления скопируй точные имена файлов в attachments.", object_schema({**version, "format":{"enum":["pdf","docx"]},"include_original":{"type":"boolean"},"draft":{"type":"boolean"}})),
    ("create_file", "Создать новый отчёт, справку или таблицу. Возвращает имя файла для attachments. Рабочие версии редактируемых документов выгружай через export_document.", GarantFile.model_json_schema()),
]:
    TOOLS.append({"name": name, "description": description, "inputSchema": schema})


def call(name: str, args: dict):
    root = Path(os.environ["P10_CHAT_DIR"]).resolve()
    if name == "prepare_section":
        _, _, current = doc_edit.current(root,args["document_id"])
        if current != args["version"]:
            raise ValueError("Исходная версия изменилась.")
        return document_sections.prepare(root,args)
    if name == "inspect_section":
        return document_sections.inspect_plan(root,args)
    if name == "update_section":
        return document_sections.update_plan(root,args)
    if name == "inspect_links":
        from docx import Document
        _, path, version = doc_edit.current(root, args["document_id"])
        if path.suffix != ".docx":
            raise ValueError("Для просмотра ссылок нужен DOCX.")
        blocks = list(doc_edit.blocks(Document(path)))
        start = args["start"]
        if start < 1 or not 1 <= args["count"] <= 40:
            raise ValueError("Укажите начало и размер страницы от 1 до 40.")
        end = min(len(blocks), start - 1 + args["count"])
        links = [{"block_id": i + 1, "paragraph": blocks[i].text,
                  "links": [{"text": h.text, "address": h.address, "anchor": h.fragment}
                            for h in blocks[i].hyperlinks]}
                 for i in range(start - 1, end) if blocks[i].hyperlinks]
        return {"version": version, "links": links,
                "next_start": end + 1 if end < len(blocks) else None}
    if name == "inspect_word":
        return document_sections.word_outline(root,args["document_id"],args["start"],args["count"])
    if name == "inspect_page":
        return document_sections.inspect(root, args["document_id"], args["page"])
    if name == "inspect_table":
        _, path, version = doc_edit.current(root, args["document_id"])
        return dict(doc_edit.table_rows(path,args["table"],args["start"]),version=version)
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
    return chat_editor.execute(root, name, args)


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
