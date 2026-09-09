"""Операции над отдельным комментарием.

Список и добавление живут под ``/tickets/{id}/comments``: комментарий
существует только в контексте заявки. Здесь остаётся адресация по собственному
идентификатору (ARCH-09).
"""

from __future__ import annotations

from fastapi import APIRouter, status

from app.core.deps import CurrentUserDep, DbDep
from app.services import tickets as service

router = APIRouter()


@router.delete(
    "/{comment_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    operation_id="deleteComment",
    summary="Удалить комментарий",
)
async def delete_comment(comment_id: int, db: DbDep, user: CurrentUserDep) -> None:
    """Удалить свой комментарий. Администратор может удалить любой."""
    await service.delete_comment(db, comment_id, user)
