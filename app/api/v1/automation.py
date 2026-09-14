"""Правила автоматизации (M15).

Правила меняют чужие заявки, поэтому и заводит их администратор. Сотруднику
доступен только след применений на своей заявке: он отвечает на вопрос «почему
у неё такой приоритет», и прятать этот ответ от того, кто ведёт заявку,
бессмысленно.

«Сухой прогон» — отдельный метод, ничего не меняющий
([ADR-0017](../../../docs/adr/0017-automation-rules.md)): правило показывают на
живом архиве до того, как оно начнёт работать.
"""

from __future__ import annotations

from fastapi import APIRouter, status

from app.core.deps import AdminDep, DbDep, StaffDep
from app.schemas.automation import ChangeOut, PreviewOut, RuleIn, RuleOut, RunOut
from app.services import automation as service

router = APIRouter()


@router.get(
    "/",
    response_model=list[RuleOut],
    operation_id="listAutomationRules",
    summary="Правила автоматизации",
)
async def list_rules(db: DbDep, _: AdminDep) -> list[RuleOut]:
    """Вернуть правила в порядке применения."""
    return [RuleOut.model_validate(item) for item in await service.listing(db)]


@router.post(
    "/",
    response_model=RuleOut,
    status_code=status.HTTP_201_CREATED,
    operation_id="createAutomationRule",
    summary="Завести правило",
)
async def create_rule(payload: RuleIn, db: DbDep, _: AdminDep) -> RuleOut:
    """Завести правило вместе с условиями и действиями."""
    return RuleOut.model_validate(await service.create(db, payload))


@router.put(
    "/{rule_id}",
    response_model=RuleOut,
    operation_id="updateAutomationRule",
    summary="Изменить правило",
)
async def update_rule(rule_id: int, payload: RuleIn, db: DbDep, _: AdminDep) -> RuleOut:
    """Заменить правило целиком.

    Журнал применений не очищается: заявка, к которой правило уже применялось,
    повторно под него не попадёт. Иначе правка означала бы новый проход по
    всему архиву.
    """
    return RuleOut.model_validate(await service.update(db, rule_id, payload))


@router.delete(
    "/{rule_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    operation_id="deleteAutomationRule",
    summary="Удалить правило",
)
async def delete_rule(rule_id: int, db: DbDep, _: AdminDep) -> None:
    """Удалить правило вместе с журналом его применений.

    Чтобы остановить правило, не теряя журнал, его отключают, а не удаляют.
    """
    await service.delete(db, rule_id)


@router.post(
    "/preview",
    response_model=list[PreviewOut],
    operation_id="previewAutomationRule",
    summary="Сухой прогон правила",
)
async def preview_rule(payload: RuleIn, db: DbDep, _: AdminDep) -> list[PreviewOut]:
    """Показать, к каким заявкам правило подошло бы, ничего не меняя.

    POST, хотя это чтение: правило приходит телом — в адресную строку набор
    условий не помещается. Ни заявки, ни журнал прогон не трогает.

    Правило передаётся целиком и может быть ещё не сохранено: смысл прогона —
    посмотреть до того, как включишь.
    """
    found = await service.preview(db, payload)
    return [
        PreviewOut(
            ticket_id=item.ticket_id,
            subject=item.subject,
            changes=[
                ChangeOut(
                    field=change.field, old_value=change.old_value, new_value=change.new_value
                )
                for change in item.changes
            ],
        )
        for item in found
    ]


@router.get(
    "/tickets/{ticket_id}",
    response_model=list[RunOut],
    operation_id="listTicketAutomation",
    summary="Какие правила применялись к заявке",
)
async def ticket_runs(ticket_id: int, db: DbDep, _: StaffDep) -> list[RunOut]:
    """Вернуть след применений по заявке.

    Доступно сотруднику, а не только администратору: это ответ на вопрос
    «почему у заявки такой приоритет», и он нужен тому, кто её ведёт.
    """
    return [
        RunOut(rule=name, applied_at=applied_at)
        for name, applied_at in await service.history(db, ticket_id)
    ]
