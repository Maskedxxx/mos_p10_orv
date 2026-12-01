from datetime import date

from nicegui import run, ui
from app.emiss_salary import ACTIVITIES, salary


def picker(control, origin):
    """Возвращает источник для текущего значения поля, в том числе при ручной правке."""
    current = {"value": control.value, "source": origin}
    status = ui.label(origin or "").classes("text-sm text-gray-600")
    status.set_visibility(bool(origin and origin != "Введено экспертом"))

    def changed():
        if control.value != current["value"]:
            current.update(value=control.value, source="Введено экспертом")
            status.set_visibility(False)
    control.on_value_change(changed)

    def show():
        with ui.dialog() as dialog, ui.card().classes("w-full max-w-lg"):
            ui.label("Зарплата по Москве").classes("text-lg font-medium")
            today = date.today().year
            year = ui.select(list(range(today + 1, 2017, -1)), value=today, label="Год расчёта").classes("w-full")
            industry = ui.select(ACTIVITIES, label="Вид деятельности", with_input=True).classes("w-full")
            period = ui.label().classes("text-sm")
            period.bind_text_from(year, "value", backward=lambda y: f"Январь–декабрь {y - 1}")
            async def apply():
                if not industry.value:
                    ui.notify("Выберите вид деятельности.")
                    return
                button.disable()
                button.props("loading")
                year.disable()
                industry.disable()
                try:
                    value, source = await run.io_bound(salary, industry.value, year.value)
                    if dialog.value:
                        current.update(value=value, source=source)
                        control.set_value(value)
                        choose.set_text("Сменить отрасль")
                        status.set_text(source)
                        status.set_visibility(True)
                        dialog.close()
                except ValueError as exc:
                    ui.notify(str(exc), type="warning")
                finally:
                    button.props(remove="loading")
                    button.enable()
                    year.enable()
                    industry.enable()
            with ui.row():
                button = ui.button("Подставить зарплату", on_click=apply)
                button.bind_enabled_from(industry, "value", backward=bool)
                ui.button("Отмена", on_click=dialog.close).props("flat")
        dialog.on("hide", lambda: dialog.delete())
        dialog.open()
    choose = ui.button("Сменить отрасль" if (origin or "").startswith("ЕМИСС №") else "Взять из ЕМИСС", on_click=show).props("flat dense")
    return current
