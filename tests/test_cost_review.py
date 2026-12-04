import json
from io import BytesIO

import pytest
from openpyxl import Workbook, load_workbook

from app import cost_review, trace


def test_review_and_export_keep_existing_sheets(tmp_runs_dir):
    rid = "cost_review_test"
    root = trace.run_dir(rid)
    root.mkdir(parents=True)
    (root / "06_map.json").write_text('{"rows":[]}', encoding="utf-8")
    proposal = {"calculations": [{"template": "3. Предоставление документов", "map_row": 1,
                                  "reason": "Время на подачу",
                                  "values": [{"cell": "C3", "value": 100, "source": "Паспорт"}]}]}
    (root / "09_costs_proposals.json").write_text(json.dumps(proposal, ensure_ascii=False))
    state = cost_review.review(rid, ["предоставление госуслуги"])
    assert state["items"][0]["values"] == {"C3": 100}
    state["items"][0].update(values={"C3": 100, "C4": 2, "C6": 100000}, confirmed=True, basis="заявки")
    cost_review.save_items(rid, state)

    book = Workbook()
    book.active.title = "Карта гипотез"
    book.active["A1"] = "исходные данные"
    path = root / "08_result.xlsx"
    book.save(path)
    output = load_workbook(BytesIO(cost_review.excel_with_costs(rid, path)), data_only=False)
    assert output["Карта гипотез"]["A1"].value == "исходные данные"
    sheet = output["Расчёты"]
    assert sheet["C3"].value == 100 and sheet["C4"].value == 2
    assert sheet["C5"].value.startswith("=ROUND") and sheet["C11"].value == "=C3*C4*C5"
    assert sheet["D3"].value == "Выбрано: заявки. Паспорт"
    assert all(cell.font.sz == 14 for row in sheet.iter_rows() for cell in row if cell.value is not None)
    assert load_workbook(path).sheetnames == ["Карта гипотез"]


def test_changed_map_or_stale_revision_cannot_silently_overwrite(tmp_runs_dir):
    rid = "cost_review_conflict"
    root = trace.run_dir(rid)
    root.mkdir(parents=True)
    (root / "06_map.json").write_text("{}", encoding="utf-8")
    first = cost_review.review(rid, ["господдержка"])
    other = dict(first)
    cost_review.save_items(rid, first)
    with pytest.raises(ValueError, match="другой вкладке"):
        cost_review.save_items(rid, other)
    (root / "06_map.json").write_text('{"updated":true}', encoding="utf-8")
    assert cost_review.review(rid, ["господдержка"])["outdated"]
    with pytest.raises(ValueError, match="Карта гипотез изменилась"):
        cost_review.save_items(rid, first)


def test_direct_refusal_count_is_used():
    from app.cost_calculator import calculate
    result = calculate("5. Доработка документов", {"C5": 5, "C6": 2, "C8": 100000})
    fields = {f["cell"]: f["value"] for f in result["fields"]}
    assert fields["C5"] == 5 and fields["C13"] == 7990


def test_extra_goods_are_included_in_cost_and_excel(tmp_runs_dir):
    from app.cost_calculator import calculate
    inputs = {"C3": 2, "C4": 100, "C5": 3, "C7": 1, "C9": 100000}
    goods = [{"name": "Услуга", "price": 20, "quantity": 5}]
    fields = {f["cell"]: f["value"] for f in calculate("7. Исполнение требования", inputs, goods)["fields"]}
    assert fields["C6"] == 400 and fields["C15"] == 2398
    rid = "cost_review_goods"
    root = trace.run_dir(rid)
    root.mkdir(parents=True)
    (root / "06_map.json").write_text("{}", encoding="utf-8")
    state = cost_review.review(rid, ["обязательные требования"])
    state["items"].append({"template": "7. Исполнение требования", "values": inputs,
                            "sources": {}, "confirmed": True, "extra_goods": goods})
    cost_review.save_items(rid, state)
    book=Workbook()
    path=root/"08_result.xlsx"
    book.save(path)
    sheet=load_workbook(BytesIO(cost_review.excel_with_costs(rid,path)))["Расчёты"]
    assert sheet["F3"].value == "Услуга" and sheet["G3"].value == 20 and sheet["H3"].value == 5
    assert sheet["C6"].value == "=C4*C5+SUMPRODUCT(G3:G3,H3:H3)"


def test_multiple_calculations_share_one_sheet_and_formulas_are_shifted(tmp_runs_dir):
    rid = "cost_review_multiple"
    root = trace.run_dir(rid)
    root.mkdir(parents=True)
    (root / "06_map.json").write_text("{}", encoding="utf-8")
    state = cost_review.review(rid, ["предоставление госуслуги", "обязательные требования"])
    state["items"] = [
        {"template": "3. Предоставление документов", "values": {"C3":100,"C4":2,"C6":100000},
         "basis":"заявки", "sources":{}, "confirmed":True},
        {"template": "7. Исполнение требования", "values":{"C3":2,"C4":100,"C5":3,"C7":1,"C9":100000},
         "extra_goods":[{"name":"Услуга","price":20,"quantity":5}], "sources":{}, "confirmed":True},
    ]
    cost_review.save_items(rid, state)
    path=root/"08_result.xlsx"
    Workbook().save(path)
    output = load_workbook(BytesIO(cost_review.excel_with_costs(rid,path)))
    assert output.sheetnames == ["Sheet", "Расчёты"]
    sheet = output["Расчёты"]
    assert all(sheet.cell(row, 1).value is None for row in range(12, 16))
    assert "исполнение новых требований" in sheet["A16"].value
    assert sheet["C21"].value == "=C19*C20+SUMPRODUCT(G18:G18,H18:H18)"
    assert sheet["C23"].value == "=ROUND(C24*(1+C25)*(1+C26)/(C27*C28),0)"
    assert sheet["C29"].value == "=C22*C23"
    assert sheet["C30"].value == "=C18*(C21+C29)"
    assert sheet["F18"].value == "Услуга"
    assert all(cell.font.sz == 14 for row in sheet.iter_rows() for cell in row if cell.value is not None)


def test_closed_history_allows_edit_and_new_calculation(tmp_runs_dir):
    from app import sessions
    rid = "history_costs"
    root = trace.run_dir(rid)
    root.mkdir(parents=True)
    (root / "06_map.json").write_text('{"rows":[]}')
    state = cost_review.review(rid, ["предоставление госуслуги"])
    state["items"].append({"template":"3. Предоставление документов",
                          "values":{"C3":100,"C4":2,"C6":100000},
                          "sources":{},"confirmed":True,"basis":"заявки"})
    cost_review.save_items(rid,state)
    summary = {"closed_at":"2026-12-04T10:00:00","version":1}
    (root / trace.SESSION_SUMMARY_FILE).write_text(json.dumps(summary))
    assert sessions.is_closed(rid)
    reopened = cost_review.review(rid,["предоставление госуслуги"])
    reopened["items"][0]["values"]["C3"] = 120
    reopened["items"].append({"template":"2. Ознакомление с НПА","values":{},
                              "sources":{},"confirmed":False})
    cost_review.save_items(rid,reopened)
    assert not sessions.is_closed(rid)
    assert json.loads((root / "sessions/01.json").read_text()) == summary
    restored = cost_review.review(rid,["предоставление госуслуги"])
    assert len(restored["items"]) == 2 and restored["items"][0]["values"]["C3"] == 120
    book = Workbook()
    path = root / "08_result.xlsx"
    book.save(path)
    output = load_workbook(BytesIO(cost_review.excel_with_costs(rid,path)))
    assert output["Расчёты"]["C3"].value == 120
    assert "Расчёты" not in load_workbook(path).sheetnames
