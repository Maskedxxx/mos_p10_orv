"""Формулы семи шаблонов Кати. Исходные названия и формулы — в cost_templates_2411.json."""
from __future__ import annotations

import ast
import json
import operator
import re
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path


def templates() -> list[dict]:
    return json.loads(Path(__file__).with_name("cost_templates_2411.json").read_text(encoding="utf-8"))


def get_template(name: str) -> dict:
    result = next((t for t in templates() if t["name"] == name), None)
    if result is None:
        raise ValueError("Шаблон расчёта не найден")
    return result


def _number(value) -> Decimal:
    if isinstance(value, bool):
        raise ValueError("Введите число")
    try:
        n = Decimal(str(value).replace(",", "."))
    except InvalidOperation:
        raise ValueError("Введите число") from None
    if not n.is_finite() or n < 0:
        raise ValueError("Введите неотрицательное конечное число")
    return n


class MissingValue(Exception):
    pass


def _formula(expression: str, resolve) -> Decimal:
    # Диапазон из Excel преобразуется в обычный список аргументов AVERAGE.
    def expand(match):
        first, start, end = match.group(1), int(match.group(2)), int(match.group(3))
        return ",".join(f"{first}{i}" for i in range(start, end + 1))

    expression = re.sub(r"\b([A-Z]+)(\d+):\1(\d+)\b", expand, expression.lstrip("="))
    node = ast.parse(expression, mode="eval")
    binary = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
              ast.Div: operator.truediv}

    def evaluate(part):
        if isinstance(part, ast.Expression):
            return evaluate(part.body)
        if isinstance(part, ast.Constant) and isinstance(part.value, (int, float)) and not isinstance(part.value, bool):
            return Decimal(str(part.value))
        if isinstance(part, ast.Name) and re.fullmatch(r"C\d+", part.id):
            value = resolve(part.id)
            if value is None:
                raise MissingValue()
            return value
        if isinstance(part, ast.BinOp) and type(part.op) in binary:
            return binary[type(part.op)](evaluate(part.left), evaluate(part.right))
        if isinstance(part, ast.Call) and isinstance(part.func, ast.Name):
            args = [evaluate(a) for a in part.args]
            if part.func.id == "ROUND" and len(args) == 2 and args[1] == 0:
                return args[0].quantize(Decimal("1"), rounding=ROUND_HALF_UP)
            if part.func.id == "AVERAGE" and args:
                return sum(args) / len(args)
        raise ValueError("Формула шаблона не поддерживается")

    try:
        return evaluate(node)
    except (ZeroDivisionError, ArithmeticError):
        raise MissingValue() from None


def calculate(name: str, inputs: dict[str, object], extra_goods: list[dict] | None = None) -> dict:
    """Поля по адресам Excel; None — данных нет, ноль — введённое значение."""
    template = get_template(name)
    allowed = {field["cell"] for field in template["fields"] if field["kind"] == "input"}
    if name == "5. Доработка документов":
        allowed.add("C5")  # Количество отказов можно ввести напрямую по примечанию Кати.
    unknown = inputs.keys() - allowed
    if unknown:
        raise ValueError("В расчёте есть неизвестные поля")
    fields = {field["cell"]: field for field in template["fields"]}
    values: dict[str, Decimal | None] = {}
    active: set[str] = set()

    def resolve(key: str) -> Decimal | None:
        if key in values:
            return values[key]
        if key not in fields or key in active:
            raise ValueError("Неверная ссылка в шаблоне")
        field = fields[key]
        kind = field["kind"]
        direct_refusals = name == "5. Доработка документов" and key == "C5" and inputs.get("C5") not in (None, "")
        raw = inputs.get(key) if kind == "input" or direct_refusals else field["value"]
        active.add(key)
        try:
            if kind == "formula" and not direct_refusals:
                try:
                    value = _formula(raw, resolve)
                    if name == "7. Исполнение требования" and key == "C6":
                        for good in extra_goods or []:
                            if good.get("price") in (None, "") or good.get("quantity") in (None, ""):
                                raise MissingValue()
                            value += _number(good["price"]) * _number(good["quantity"])
                except MissingValue:
                    value = None
            else:
                value = None if raw is None or raw == "" else _number(raw)
            values[key] = value
            return value
        finally:
            active.remove(key)

    result = []
    for field in template["fields"]:
        value = resolve(field["cell"])
        result.append({**field, "value": float(value) if value is not None else None})
    return {"name": name, "title": template["title"], "fields": result}


BY_ACT_TYPE = {
    "контрольно-надзорная деятельность": (1, 2),
    "господдержка": (2, 3, 4, 5),
    "предоставление госуслуги": (2, 3, 4, 5, 6),
    "руководство по соблюдению обязательных требований": (1, 2),
    "обязательные требования": (2, 3, 7),
    "нет подходящего типа": (2,),
}


def for_act_types(types: list[str]) -> list[dict]:
    available = set()
    for act_type in types:
        if act_type not in BY_ACT_TYPE:
            raise ValueError(f"Неизвестный тип акта: {act_type}")
        available.update(BY_ACT_TYPE[act_type])
    return [item for i, item in enumerate(templates(), start=1) if i in available]
