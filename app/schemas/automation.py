"""Схемы правил автоматизации (M15)."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.domain.automation import ActionKind, ConditionField, Operator, TriggerKind


class ConditionIn(BaseModel):
    """Одна проверка правила."""

    model_config = ConfigDict(extra="forbid")

    field: ConditionField
    operator: Operator
    # Строка на все случаи: в одном поле и номер приоритета, и кусок темы, и
    # число минут. Допустимость пары «поле — оператор» проверяет сервис.
    value: Annotated[str, StringConstraints(max_length=200)] = ""


class ConditionOut(ConditionIn):
    """Проверка в ответе."""

    model_config = ConfigDict(from_attributes=True)


class ActionIn(BaseModel):
    """Одно действие правила."""

    model_config = ConfigDict(extra="forbid")

    kind: ActionKind
    value: Annotated[str, StringConstraints(max_length=200)] = ""


class ActionOut(ActionIn):
    """Действие в ответе."""

    model_config = ConfigDict(from_attributes=True)


class RuleIn(BaseModel):
    """Правило целиком.

    Условия и действия передаются вместе с правилом: правят его как единое
    целое, и частичное обновление оставило бы условие от прежней версии рядом с
    действием от новой.
    """

    model_config = ConfigDict(extra="forbid")

    name: Annotated[str, StringConstraints(min_length=2, max_length=100)]
    trigger: TriggerKind
    is_active: bool = True
    # Порядок применения внутри прохода. Значим только когда два правила меняют
    # одно поле.
    position: Annotated[int, Field(ge=0, le=1000)] = 0
    conditions: list[ConditionIn] = Field(default_factory=list)
    actions: list[ActionIn]


class RuleOut(BaseModel):
    """Правило в ответе."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    trigger: TriggerKind
    is_active: bool
    position: int
    created_at: datetime
    updated_at: datetime
    conditions: list[ConditionOut] = Field(default_factory=list)
    actions: list[ActionOut] = Field(default_factory=list)


class ChangeOut(BaseModel):
    """Одно изменение, которое сделало бы правило."""

    field: str
    old_value: str | None = None
    new_value: str | None = None


class PreviewOut(BaseModel):
    """Заявка, попавшая под правило при «сухом прогоне».

    ``changes`` пуст, когда заявка уже в нужном состоянии: правило совпало, но
    менять нечего. Это осмысленный результат, а не пустой ответ.
    """

    ticket_id: int
    subject: str
    changes: list[ChangeOut] = Field(default_factory=list)


class RunOut(BaseModel):
    """След применения правила к заявке."""

    rule: str
    applied_at: datetime
