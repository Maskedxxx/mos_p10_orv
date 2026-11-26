import pytest

from app.cost_calculator import calculate, for_act_types


def values(name, inputs):
    return {f["cell"]: f["value"] for f in calculate(name, inputs)["fields"]}


def test_provision_formula_and_missing_values():
    name = "3. Предоставление документов"
    assert values(name, {"C3": 100, "C4": 2, "C6": 100000})["C11"] == 159800
    missing = values(name, {"C3": 100, "C4": 2})
    assert missing["C5"] is None and missing["C11"] is None
    assert values(name, {"C3": 0, "C4": 2, "C6": 100000})["C11"] == 0


def test_paper_calculation_handles_missing_and_zero_divisor():
    name = "4. Бумаж. документооборот"
    output = values(name, {"C3": 100, "C4": 1, "C6": 500, "C8": 100, "C9": 0,
                           "C10": 100, "C11": 0, "C13": 1, "C14": 1, "C15": 1,
                           "C16": 1, "C18": 1, "C20": 100000})
    assert output["C5"] is None and output["C25"] is None


def test_type_mapping_and_invalid_inputs():
    names = [x["name"] for x in for_act_types(["господдержка", "обязательные требования"])]
    assert names == ["2. Ознакомление с НПА", "3. Предоставление документов",
                     "4. Бумаж. документооборот", "5. Доработка документов", "7. Исполнение требования"]
    assert [x["name"] for x in for_act_types(["нет подходящего типа"])] == ["2. Ознакомление с НПА"]
    with pytest.raises(ValueError):
        calculate("3. Предоставление документов", {"C3": -1})
    with pytest.raises(ValueError):
        calculate("3. Предоставление документов", {"C5": 100})
    with pytest.raises(ValueError):
        for_act_types(["неизвестно"])
