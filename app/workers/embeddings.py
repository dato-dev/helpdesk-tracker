"""Воркер расчёта векторов (M14).

Расписание и разбор отказов; сам расчёт — в ``services.knowledge`` (статьи) и
``services.triage`` (заявки, вместе с их разбором).

Почему фоном, а не при сохранении статьи: это обращение к чужой модели по
сети. Статья не должна сохраняться дольше, чем отвечает поставщик, а недоступный
поставщик не должен мешать её сохранить.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from loguru import logger

from app.core.config import settings
from app.integrations.embeddings import (
    EmbeddingError,
    PermanentEmbeddingError,
    get_embedding_client,
)
from app.services import knowledge as knowledge_service
from app.services import triage as triage_service

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession
    from valkey.asyncio import Valkey


async def embed_once(db: AsyncSession, valkey: Valkey) -> int:
    """Выполнить один проход расчёта.

    Возвращает число обработанных записей: ненулевое означает, что работа не
    кончилась и следующий проход можно начать сразу.

    Статьи идут первыми: без них не работает подсказка, которая показывается
    человеку, пока он печатает, — а разбор заявки подождёт следующего прохода.

    За расчётом вектора заявки следом идёт автотриаж (M14): вектор уже на
    руках, и отдельный проход по тем же строкам был бы лишним обращением к
    базе.

    Отказ поставщика не роняет проход: остальные циклы воркера — доставка
    уведомлений, контроль сроков, операции в трекерах — к модели отношения не
    имеют.
    """
    embedder = get_embedding_client()
    if embedder is None:  # pragma: no cover — цикл не поднимается без настройки
        return 0

    batch_size = settings.EMBEDDING_BATCH_SIZE
    try:
        handled = await knowledge_service.embed_pending(db, embedder, batch_size=batch_size)
        return handled + await triage_service.embed_pending(
            db, valkey, embedder, batch_size=batch_size
        )
    except PermanentEmbeddingError as exc:
        # Неверный ключ или размерность: повтор не поможет, и об этом надо
        # сказать громко — иначе векторный поиск молча остаётся пустым.
        logger.error("Эмбеддинги настроены неверно: {reason}", reason=exc)
        await db.rollback()
        return 0
    except EmbeddingError as exc:
        logger.warning("Поставщик эмбеддингов недоступен: {reason}", reason=exc)
        await db.rollback()
        return 0
