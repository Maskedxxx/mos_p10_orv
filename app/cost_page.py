"""Экран проверки расчётов для завершённого разбора."""
from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
import re

from nicegui import ui

from app import cost_review, sessions, trace
from app.emiss_picker import picker
from app.contracts import RunMeta
from app.cost_calculator import calculate, for_act_types


INPUT_LABELS = {
    "1. КНД": {"C3": "Количество контролируемых лиц", "C4": "Продолжительность проверки, часов",
               "C5": "Проверок на одно лицо в год", "C6": "Сотрудников органа на одной проверке",
               "C7": "Сотрудников компании на одной проверке",
               "C13": "Среднемесячная зарплата сотрудника органа, ₽",
               "C15": "Среднемесячная зарплата сотрудника компании, ₽"},
    "2. Ознакомление с НПА": {"C3": "Количество контролируемых лиц",
                               "C4": "Время на ознакомление с актом, часов",
                               "C6": "Среднемесячная зарплата за предыдущий год, ₽"},
    "3. Предоставление документов": {"C3": "Количество заявок или субъектов регулирования",
                                    "C4": "Время на сбор и подачу заявки, часов",
                                    "C6": "Среднемесячная зарплата за предыдущий год, ₽"},
    "4. Бумаж. документооборот": {
        "C3": "Количество заявок или субъектов регулирования", "C4": "Листов на одну заявку",
        "C6": "Стоимость пачки бумаги, 500 листов, ₽", "C8": "Стоимость картриджа 1, ₽",
        "C9": "Ресурс картриджа 1, листов", "C10": "Стоимость картриджа 2, ₽",
        "C11": "Ресурс картриджа 2, листов", "C13": "Стоимость такси за 1 км, ₽",
        "C14": "Расстояние от организации 1 до органа, км",
        "C15": "Расстояние от организации 2 до органа, км",
        "C16": "Расстояние от организации 3 до органа, км",
        "C18": "Время на подготовку заявки, часов",
        "C20": "Среднемесячная зарплата за предыдущий год, ₽"},
    "5. Доработка документов": {"C3": "Количество отказов в приёме документов",
                                 "C4": "Доля отказов из-за неполного комплекта, %",
                                 "C6": "Время на формирование отказа, часов",
                                 "C8": "Среднемесячная зарплата за предыдущий год, ₽"},
    "6. Упразднение госуслуги": {"C3": "Количество заявок за год",
                                  "C4": "Количество заявок с готовым результатом",
                                  "C5": "Количество сотрудников, оказывающих услугу",
                                  "C6": "Время на приём и регистрацию заявки, часов",
                                  "C7": "Время на предоставление услуги, часов",
                                  "C9": "Среднемесячная зарплата за предыдущий год, ₽"},
    "7. Исполнение требования": {"C3": "Количество контролируемых лиц",
                                  "C4": "Стоимость товара или услуги, ₽",
                                  "C5": "Количество товара или услуг в год",
                                  "C7": "Время на исполнение требования, часов",
                                  "C9": "Среднемесячная зарплата за предыдущий год, ₽"},
}
TOTAL_CELLS = {
    "1. КНД": "C18", "2. Ознакомление с НПА": "C11", "3. Предоставление документов": "C11",
    "4. Бумаж. документооборот": "C25", "5. Доработка документов": "C13",
    "6. Упразднение госуслуги": "C14", "7. Исполнение требования": "C15",
}


def render(run_id: str, download=None) -> None:
    try:
        meta = trace.load_json(run_id, trace.META_FILE, RunMeta)
        types = meta.act_types
        available = for_act_types(types)
        state = cost_review.review(run_id, types)
    except (OSError, ValueError) as error:
        ui.label(f"Не удалось открыть расчёты: {error}").classes("text-red-700")
        return
    with ui.card().classes("w-full p-5 gap-3"):
        ui.label("Расчёты издержек").classes("text-xl font-bold")
        if state["outdated"]:
            ui.label("Карта гипотез изменилась. Расчёты нужно подготовить заново.").classes("text-red-700")
            return
        if sessions.is_closed(run_id):
            ui.label("Завершённый прогон · только просмотр").classes("p10-meta")
            if not state["items"]:
                ui.label("Сохранённых расчётов нет.")
            for item in state["items"]:
                with ui.expansion(item["template"] + (" · подтверждён" if item["confirmed"] else " · черновик")).classes("p10-entry"):
                    for f in calculate(item["template"], item["values"], item.get("extra_goods"))["fields"]:
                        if f["kind"] == "input" or f["cell"] == TOTAL_CELLS[item["template"]]:
                            title = INPUT_LABELS[item["template"]].get(f["cell"], "Итоговые издержки, ₽")
                            value = "—" if f["value"] is None else f'{f["value"]:,.2f}'.replace(",", " ")
                            ui.label(f"{title} · {value}")
                            source = item.get("sources", {}).get(f["cell"])
                            if source:
                                ui.label(source).classes("p10-meta")
            if download and any(i["confirmed"] for i in state["items"]):
                ui.button("Скачать итоговый Excel", icon="download", on_click=download).props("outline")
            return
        if state["note"] and not state["items"]:
            ui.label(state["note"]).classes("text-sm")
        body = ui.column().classes("w-full")

        def draw():
            body.clear()
            with body:
                if not state["items"]:
                    ui.label("Предложений пока нет. Выберите шаблон вручную.").classes("text-sm text-gray-600")
                for index, item in enumerate(state["items"]):
                    with ui.expansion(item["template"] + (" · подтверждён" if item["confirmed"] else ""),
                                      value=True).classes("w-full border rounded p-2"):
                        if item.get("reason"):
                            reason = re.split(r"(?<=[.!?])\s+", item["reason"].strip(), maxsplit=1)[0]
                            ui.label("ИИ предложил этот расчёт: " + reason).classes("text-base text-gray-700")
                        if item["template"] == "6. Упразднение госуслуги":
                            ui.label("Число сотрудников пока не используется в формуле — ожидается уточнение эксперта.").classes("text-sm text-amber-800")

                        fields = calculate(item["template"], item["values"], item.get("extra_goods"))["fields"]
                        controls = {}
                        salaries = {}
                        basis = None
                        if item["template"] in ("3. Предоставление документов", "4. Бумаж. документооборот"):
                            basis = ui.select(["заявки", "субъекты регулирования"], value=item.get("basis"),
                                              label="Что учитываем в расчёте?").props("outlined").classes("w-full")
                        ui.label("Исходные данные").classes("text-lg font-medium")
                        for field in fields:
                            if field["kind"] != "input":
                                continue
                            title = field["name"].split("\n", 1)[0].strip()
                            title = re.sub(r"\s*\([^()]*стр\.[^()]*\)\s*$", "", title).strip()
                            title = INPUT_LABELS.get(item["template"], {}).get(field["cell"], title)
                            with ui.column().classes("w-full gap-1"):
                                label = ui.label(title).classes("text-base font-medium whitespace-normal")
                                if basis is not None and field["cell"] == "C3":
                                    label.bind_text_from(basis, "value", backward=lambda value:
                                        "Количество заявок" if value == "заявки" else
                                        "Количество субъектов регулирования" if value else
                                        "Количество заявок или субъектов регулирования")
                                controls[field["cell"]] = ui.number(
                                    placeholder="Введите значение",
                                    value=item["values"].get(field["cell"]),
                                ).props("outlined dense").classes("w-full")
                                source = item.get("sources", {}).get(field["cell"])
                                if "fedstat.ru/indicator/57824" in field["note"]:
                                    salaries[field["cell"]] = picker(controls[field["cell"]], source)
                                elif source and source != "Введено экспертом":
                                    ui.label(f"Источник: {source}").classes("text-sm text-gray-600")
                        if item["template"] == "5. Доработка документов":
                            ui.label("Если количество отказов известно напрямую").classes("text-sm font-medium")
                            controls["C5"] = ui.number(
                                placeholder="Количество отказов",
                                value=item["values"].get("C5"),
                            ).props("outlined dense").classes("w-full")
                        ui.label("Результат").classes("text-lg font-medium")
                        result_cells = {
                            "1. КНД": ("C16", "C17", "C18"),
                            "6. Упразднение госуслуги": ("C15", "C16", "C14"),
                        }.get(item["template"], (TOTAL_CELLS[item["template"]],))
                        result_labels = {}
                        for key in result_cells:
                            field = next(f for f in fields if f["cell"] == key)
                            value = ("Заполните исходные данные" if field["value"] is None else
                                     f'{int(Decimal(str(field["value"])).quantize(Decimal("1"), rounding=ROUND_HALF_UP)):,} ₽'.replace(",", " "))
                            title = field["name"].split("\n", 1)[0].strip()
                            title = re.sub(r"\s*\([^()]*стр\.[^()]*\)\s*$", "", title).strip()
                            if key == TOTAL_CELLS[item["template"]]:
                                title = "Итоговые издержки"
                            result_labels[key] = (title, ui.label(title + ": " + value).classes("text-base font-medium"))
                        with ui.expansion("Параметры расчёта").classes("w-full"):
                            for field in fields:
                                if field["kind"] == "fixed":
                                    name = field["name"].split("\n", 1)[0].strip()
                                    value = f'{field["value"] * 100:g}%' if field["value"] in (0.08, 0.302) else f'{field["value"]:g}'
                                    ui.label(f"{name}: {value}").classes("text-sm")

                        goods_controls = []
                        if item["template"] == "7. Исполнение требования":
                            for number, good in enumerate(item.get("extra_goods", []), 1):
                                ui.label(f"Дополнительный товар или услуга {number}").classes("font-medium")
                                label = ui.input("Наименование", value=good.get("name", "")).classes("w-full")
                                price = ui.number("Средняя стоимость, руб.", value=good.get("price")).classes("w-full")
                                count = ui.number("Количество в год, ед.", value=good.get("quantity")).classes("w-full")
                                goods_controls.append((label, price, count))

                        def preview(controls=controls, goods_controls=goods_controls, labels=result_labels,
                                    template=item["template"]):
                            values = {key: control.value for key, control in controls.items()}
                            goods = [{"price": price.value, "quantity": count.value} for _, price, count in goods_controls]
                            try:
                                amounts = {f["cell"]: f["value"] for f in calculate(template, values, goods)["fields"]}
                            except ValueError:
                                amounts = {}
                            for key, (title, label) in labels.items():
                                amount = amounts.get(key)
                                formatted = "Заполните исходные данные" if amount is None else (
                                    f'{Decimal(str(amount)).quantize(Decimal("1"), rounding=ROUND_HALF_UP):,} ₽'.replace(",", " "))
                                label.set_text(f"{title}: {formatted}")

                        for control in controls.values():
                            control.on_value_change(lambda fn=preview: fn())
                        for _, price, count in goods_controls:
                            for control in (price, count):
                                control.on_value_change(lambda fn=preview: fn())

                        def update(confirm: bool, index=index, controls=controls, basis=basis,
                                   goods_controls=goods_controls, salaries=salaries):
                            if sessions.is_closed(run_id):
                                ui.notify("Сессия завершена. Расчёты доступны только для просмотра.", type="warning")
                                return
                            current = state["items"][index]
                            previous = current["values"]
                            updated = {key: control.value for key, control in controls.items()
                                       if control.value is not None}
                            goods = [{"name": label.value, "price": price.value, "quantity": count.value}
                                     for label, price, count in goods_controls]
                            try:
                                result = calculate(current["template"], updated, goods)
                                if confirm and basis is not None and not basis.value:
                                    raise ValueError("Выберите: субъекты регулирования или заявки.")
                                if confirm and any(not (g["name"] or "").strip() for g in goods):
                                    raise ValueError("Укажите названия дополнительных товаров или услуг.")
                                unused = {"C3", "C4"} if current["template"] == "5. Доработка документов" and "C5" in updated else set()
                                if confirm and any(f["value"] is None and f["cell"] not in unused for f in result["fields"]):
                                    raise ValueError("Заполните все необходимые поля для расчёта.")
                                sources = dict(current.get("sources", {}))
                                for key, value in updated.items():
                                    if previous.get(key) != value:
                                        sources[key] = "Введено экспертом"
                                for key, entry in salaries.items():
                                    if key not in updated:
                                        sources.pop(key, None)
                                    elif entry["source"]:
                                        sources[key] = entry["source"]
                                current.update(values=updated, sources=sources, confirmed=confirm,
                                               basis=basis.value if basis is not None else None,
                                               extra_goods=goods)
                                cost_review.save_items(run_id, state)
                            except (ValueError, OSError) as error:
                                ui.notify(str(error), type="negative")
                                return
                            ui.notify("Расчёт подтверждён" if confirm else "Расчёт обновлён", type="positive")
                            draw()

                        with ui.row():
                            ui.button("Рассчитать", on_click=lambda fn=update: fn(False)).props("outline")
                            ui.button("Добавить в итоговый Excel",
                                      on_click=lambda fn=update: fn(True)).props("unelevated")
                            if item["template"] == "7. Исполнение требования":
                                def add_good(index=index, fn=update):
                                    fn(False)
                                    state["items"][index].setdefault("extra_goods", []).append(
                                        {"name": "", "price": None, "quantity": None})
                                    draw()
                                ui.button("Добавить товар или услугу", on_click=add_good).props("flat")

                if download and any(i["confirmed"] for i in state["items"]):
                    ui.button("Скачать итоговый Excel", icon="download", on_click=download).props("unelevated")
        draw()
        names = [t["name"] for t in available]
        if names:
            select = ui.select(names, label="Добавить расчёт вручную").classes("w-full")
            def add():
                if sessions.is_closed(run_id) or not select.value:
                    ui.notify("Выберите доступный шаблон в открытой сессии.", type="warning")
                    return
                state["items"].append({"template": select.value, "map_row": None, "reason": "",
                                       "values": {}, "sources": {}, "confirmed": False})
                try:
                    cost_review.save_items(run_id, state)
                except (ValueError, OSError) as error:
                    state["items"].pop()
                    ui.notify(str(error), type="negative")
                    return
                draw()
            ui.button("Добавить расчёт", on_click=add).props("outline")
