"""Предложения расчётов по карте гипотез и доступным шаблонам."""
from __future__ import annotations

import json
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app import config
from app.contracts import ActPassport, DataRequest, HypothesisMap
from app.cost_calculator import for_act_types
from app.runner import call
from app.trace import add_cost, save_json


class CostValue(BaseModel):
    model_config = ConfigDict(extra="forbid")
    cell: str = Field(description="Адрес входной ячейки C из выбранного шаблона.")
    value: float = Field(ge=0, allow_inf_nan=False, description="Число из переданных материалов.")
    source: str = Field(min_length=1, description="Конкретный раздел и фрагмент переданных материалов, где указано число.")

    @field_validator("source")
    @classmethod
    def source_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Укажите источник значения")
        return value


class CostProposal(BaseModel):
    model_config = ConfigDict(extra="forbid")
    template: str = Field(description="Точное название доступного шаблона.")
    map_row: int = Field(ge=1, description="Номер строки карты гипотез с эффектом.")
    effect_index: int = Field(ge=1, description="Номер эффекта в списке effects выбранной строки карты, начиная с 1.")
    reason: str = Field(min_length=1, description="Почему шаблон соответствует эффекту.")
    values: list[CostValue] = Field(default_factory=list, description="Только найденные входные данные с источниками.")


class CostProposals(BaseModel):
    model_config = ConfigDict(extra="forbid")
    calculations: list[CostProposal] = Field(default_factory=list)
    note: str = Field(default="", description="Пояснение, если расчёты не предложены.")

    @model_validator(mode="after")
    def check_context(self, info):
        if info.context is None:
            return self
        ctx = info.context
        templates = {t["name"]: t for t in ctx.get("templates", [])}
        rows = ctx.get("rows", {})
        seen = set()
        for proposal in self.calculations:
            if (proposal.template not in templates or proposal.map_row not in rows
                    or proposal.effect_index > rows[proposal.map_row]):
                raise ValueError("Указан недоступный шаблон или отсутствующий эффект карты")
            key = (proposal.template, proposal.map_row, proposal.effect_index)
            if key in seen:
                raise ValueError("Одинаковый расчёт предложен дважды")
            seen.add(key)
            allowed = {f["cell"] for f in templates[proposal.template]["fields"] if f["kind"] == "input"}
            if proposal.template == "5. Доработка документов":
                allowed.add("C5")
            cells = [v.cell for v in proposal.values]
            if len(cells) != len(set(cells)) or not set(cells).issubset(allowed):
                raise ValueError("Указаны повторные или недоступные входные поля")
        return self


def propose(passport: ActPassport, hypothesis_map: HypothesisMap, request: DataRequest,
            act_types: list[str], run_id: str, *, timeout_s: int = 900) -> CostProposals | None:
    available = for_act_types(act_types)
    if not available or not hypothesis_map.rows:
        result = CostProposals(note="Нет строк карты или доступных шаблонов.")
        save_json(run_id, "09_costs_proposals.json", result)
        return result
    packet = {
        "act_types": act_types,
        "passport": passport.model_dump(mode="json"),
        "map": hypothesis_map.model_dump(mode="json"),
        "request": request.model_dump(mode="json"),
        "templates": available,
    }
    prompt = (config.PROJECT_ROOT / "prompts/09_costs.md").read_text(encoding="utf-8")
    result = call(prompt, json.dumps(packet, ensure_ascii=False), CostProposals,
                  run_id=run_id, trace_name="09_costs.raw.json", allowed_tools=[],
                  timeout_s=timeout_s,
                  validation_context={"templates": available, "rows": {row.row_id: len(row.effects) for row in hypothesis_map.rows}})
    add_cost(run_id, result.cost_usd)
    if not result.ok or result.value is None:
        return None
    save_json(run_id, "09_costs_proposals.json", result.value)
    return result.value
