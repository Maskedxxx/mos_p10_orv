import pytest
from pydantic import ValidationError

from app.cost_calculator import for_act_types
from app.nodes.costs import CostProposals


def test_only_available_template_and_existing_map_row():
    context = {"templates": for_act_types(["предоставление госуслуги"]), "rows": {2: 1}}
    item = {"template": "3. Предоставление документов", "map_row": 2, "effect_index": 1, "reason": "Затраты на подачу",
            "values": [{"cell": "C3", "value": 100, "source": "Паспорт, число заявок"}]}
    result = CostProposals.model_validate({"calculations": [item]}, context=context)
    assert result.calculations[0].values[0].value == 100
    for change in ({"map_row": 9}, {"template": "1. КНД"},
                   {"values": [{"cell": "C5", "value": 1, "source": "Паспорт"}]},
                   {"values": [{"cell": "C3", "value": 1, "source": ""}]}):
        with pytest.raises(ValidationError):
            CostProposals.model_validate({"calculations": [{**item, **change}]}, context=context)


def test_duplicate_same_effect_and_template_is_rejected():
    context = {"templates": for_act_types(["предоставление госуслуги"]), "rows": {2: 1}}
    item = {"template": "3. Предоставление документов", "map_row": 2, "effect_index": 1, "reason": "Затраты", "values": []}
    with pytest.raises(ValidationError):
        CostProposals.model_validate({"calculations": [item, item]}, context=context)
