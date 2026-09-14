"""База знаний: статьи, права и версии (M14).

Полнотекстовый поиск сюда не входит: его обеспечивает СУБД, и его тесты живут
в ``tests/integration``. Здесь — то, за что отвечает код: кому статья видна,
что порождает версию и что защищает от потери чужой правки.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from app.domain.knowledge import ArticleState, Visibility
from tests import factories

if TYPE_CHECKING:
    from httpx import AsyncClient
    from sqlalchemy.ext.asyncio import AsyncSession

ENDPOINT = "/api/v1/knowledge/"


def _payload(**overrides: Any) -> dict[str, Any]:
    """Новая статья."""
    return {
        "title": "Как подключить сетевой принтер",
        "body": "Откройте «Параметры» → «Принтеры» → «Добавить принтер».",
        **overrides,
    }


# --- Права ---------------------------------------------------------------------- #


async def test_requester_cannot_write(client: AsyncClient, as_user: dict[str, str]) -> None:
    """Заявитель статьи не пишет: это ответ от имени службы."""
    response = await client.post(ENDPOINT, json=_payload(), headers=as_user)
    assert response.status_code == 403


async def test_reading_requires_session(client: AsyncClient) -> None:
    """Без токена база знаний закрыта."""
    assert (await client.get(ENDPOINT)).status_code == 401


async def test_requester_reads_published_public(
    client: AsyncClient, seeded_db: AsyncSession, as_user: dict[str, str]
) -> None:
    """Заявителю доступна опубликованная публичная статья.

    В этом и смысл базы знаний: ответ должен находиться до создания заявки.
    """
    article = await factories.create_article(seeded_db, title="Сброс пароля")
    await seeded_db.commit()

    response = await client.get(f"{ENDPOINT}{article.id}", headers=as_user)

    assert response.status_code == 200
    assert response.json()["title"] == "Сброс пароля"


@pytest.mark.parametrize(
    ("state", "visibility"),
    [
        (ArticleState.PUBLISHED, Visibility.INTERNAL),
        (ArticleState.DRAFT, Visibility.PUBLIC),
        (ArticleState.ARCHIVED, Visibility.PUBLIC),
    ],
)
async def test_hidden_article_reads_as_missing(
    client: AsyncClient,
    seeded_db: AsyncSession,
    as_user: dict[str, str],
    state: ArticleState,
    visibility: Visibility,
) -> None:
    """Недоступная статья отвечает «не найдена», а не «нет прав».

    403 подтвердил бы её существование и позволил бы перебором выяснить, о чём
    пишет поддержка внутри.
    """
    article = await factories.create_article(seeded_db, state=state, visibility=visibility)
    await seeded_db.commit()

    response = await client.get(f"{ENDPOINT}{article.id}", headers=as_user)
    assert response.status_code == 404


async def test_listing_hides_internal_from_requester(
    client: AsyncClient, seeded_db: AsyncSession, as_user: dict[str, str]
) -> None:
    """Внутренние статьи не попадают ни в список, ни в его счётчик.

    Счётчик, считающий скрытое, выдаёт его существование не хуже самой записи.
    """
    await factories.create_article(seeded_db, title="Публичная")
    await factories.create_article(seeded_db, title="Внутренняя", visibility=Visibility.INTERNAL)
    await seeded_db.commit()

    body = (await client.get(ENDPOINT, headers=as_user)).json()

    assert body["total"] == 1
    assert [item["title"] for item in body["items"]] == ["Публичная"]


async def test_staff_sees_drafts(
    client: AsyncClient, seeded_db: AsyncSession, as_agent: dict[str, str]
) -> None:
    """Сотруднику видны черновики: это его рабочий материал."""
    await factories.create_article(seeded_db, title="Черновик", state=ArticleState.DRAFT)
    await seeded_db.commit()

    body = (await client.get(ENDPOINT, headers=as_agent)).json()
    assert body["total"] == 1


# --- Создание ------------------------------------------------------------------- #


async def test_article_starts_as_draft(client: AsyncClient, as_agent: dict[str, str]) -> None:
    """Без явного состояния статья создаётся черновиком.

    Опубликовать написанное наполовину проще, чем отозвать опубликованное.
    """
    created = await client.post(ENDPOINT, json=_payload(), headers=as_agent)

    assert created.status_code == 201
    assert created.json()["state"] == ArticleState.DRAFT
    assert created.json()["published_at"] is None


async def test_slug_built_from_title(client: AsyncClient, as_agent: dict[str, str]) -> None:
    """Адрес собирается из заголовка транслитерацией."""
    created = await client.post(ENDPOINT, json=_payload(), headers=as_agent)

    assert created.json()["slug"] == "kak-podklyuchit-setevoi-printer"


async def test_duplicate_title_gets_own_slug(client: AsyncClient, as_agent: dict[str, str]) -> None:
    """Второй статье с тем же заголовком подбирается свободный адрес.

    Адрес уникален: иначе вторая статья перетирала бы ссылку на первую.
    """
    first = await client.post(ENDPOINT, json=_payload(), headers=as_agent)
    second = await client.post(ENDPOINT, json=_payload(), headers=as_agent)

    assert first.json()["slug"] != second.json()["slug"]


async def test_publishing_sets_the_date(client: AsyncClient, as_agent: dict[str, str]) -> None:
    """Публикация проставляет дату."""
    created = await client.post(
        ENDPOINT, json=_payload(state=ArticleState.PUBLISHED), headers=as_agent
    )

    assert created.json()["published_at"] is not None


async def test_unknown_category_rejected(client: AsyncClient, as_agent: dict[str, str]) -> None:
    """Несуществующая категория — ошибка, а не молчаливый NULL."""
    response = await client.post(ENDPOINT, json=_payload(category_id=9999), headers=as_agent)
    assert response.status_code == 422


# --- Версии --------------------------------------------------------------------- #


async def test_edit_creates_version(
    client: AsyncClient, seeded_db: AsyncSession, as_agent: dict[str, str]
) -> None:
    """Правка текста порождает версию и поднимает номер."""
    article = await factories.create_article(seeded_db)
    await seeded_db.commit()

    updated = await client.patch(
        f"{ENDPOINT}{article.id}", json={"body": "Новый текст"}, headers=as_agent
    )

    assert updated.json()["version"] == 2
    history = await client.get(f"{ENDPOINT}{article.id}/versions", headers=as_agent)
    assert [item["version"] for item in history.json()] == [2, 1]


async def test_metadata_change_makes_no_version(
    client: AsyncClient, seeded_db: AsyncSession, as_agent: dict[str, str]
) -> None:
    """Смена видимости версию не порождает.

    Текст не менялся — плодить одинаковые снимки незачем.
    """
    article = await factories.create_article(seeded_db)
    await seeded_db.commit()

    updated = await client.patch(
        f"{ENDPOINT}{article.id}",
        json={"visibility": Visibility.INTERNAL},
        headers=as_agent,
    )

    assert updated.json()["version"] == 1


async def test_stale_version_is_refused(
    client: AsyncClient, seeded_db: AsyncSession, as_agent: dict[str, str]
) -> None:
    """Правка от устаревшей версии отклоняется.

    Иначе двое, открывшие статью одновременно, молча затирали бы работу друг
    друга — и заметил бы это только читатель, получивший неверный ответ.
    """
    article = await factories.create_article(seeded_db)
    await seeded_db.commit()
    await client.patch(f"{ENDPOINT}{article.id}", json={"body": "Правка А"}, headers=as_agent)

    response = await client.patch(
        f"{ENDPOINT}{article.id}",
        json={"body": "Правка Б", "version": 1},
        headers=as_agent,
    )

    assert response.status_code == 409
    assert "актуальна 2" in response.json()["detail"]


async def test_matching_version_passes(
    client: AsyncClient, seeded_db: AsyncSession, as_agent: dict[str, str]
) -> None:
    """Правка от актуальной версии проходит."""
    article = await factories.create_article(seeded_db)
    await seeded_db.commit()

    response = await client.patch(
        f"{ENDPOINT}{article.id}", json={"body": "Правка", "version": 1}, headers=as_agent
    )

    assert response.status_code == 200


async def test_restore_copies_forward(
    client: AsyncClient, seeded_db: AsyncSession, as_agent: dict[str, str]
) -> None:
    """Возврат к прежней версии копирует её вперёд, а не стирает историю.

    История append-only: промежуточная правка остаётся видна, и понятно, что
    именно откатили.
    """
    article = await factories.create_article(seeded_db, body="Первый текст")
    await seeded_db.commit()
    await client.patch(f"{ENDPOINT}{article.id}", json={"body": "Испорчено"}, headers=as_agent)

    restored = await client.post(f"{ENDPOINT}{article.id}/versions/1/restore", headers=as_agent)

    assert restored.json()["body"] == "Первый текст"
    assert restored.json()["version"] == 3
    history = await client.get(f"{ENDPOINT}{article.id}/versions", headers=as_agent)
    assert [item["version"] for item in history.json()] == [3, 2, 1]


async def test_restoring_missing_version_refused(
    client: AsyncClient, seeded_db: AsyncSession, as_agent: dict[str, str]
) -> None:
    """Несуществующая версия не восстанавливается."""
    article = await factories.create_article(seeded_db)
    await seeded_db.commit()

    response = await client.post(f"{ENDPOINT}{article.id}/versions/99/restore", headers=as_agent)
    assert response.status_code == 404


async def test_history_closed_to_requester(
    client: AsyncClient, seeded_db: AsyncSession, as_user: dict[str, str]
) -> None:
    """Историю правок заявитель не видит: ему важен ответ, а не его черновики."""
    article = await factories.create_article(seeded_db)
    await seeded_db.commit()

    response = await client.get(f"{ENDPOINT}{article.id}/versions", headers=as_user)
    assert response.status_code == 403


# --- Удаление -------------------------------------------------------------------- #


async def test_delete_requires_staff(
    client: AsyncClient, seeded_db: AsyncSession, as_user: dict[str, str]
) -> None:
    """Удалять статьи заявитель не может."""
    article = await factories.create_article(seeded_db)
    await seeded_db.commit()

    assert (await client.delete(f"{ENDPOINT}{article.id}", headers=as_user)).status_code == 403


async def test_deleted_article_is_gone(
    client: AsyncClient, seeded_db: AsyncSession, as_agent: dict[str, str]
) -> None:
    """Удалённая статья больше не читается."""
    article = await factories.create_article(seeded_db)
    await seeded_db.commit()

    removed = await client.delete(f"{ENDPOINT}{article.id}", headers=as_agent)

    assert removed.status_code == 204
    assert (await client.get(f"{ENDPOINT}{article.id}", headers=as_agent)).status_code == 404


# --- Подсказки ------------------------------------------------------------------- #


async def test_empty_query_returns_nothing(client: AsyncClient, as_user: dict[str, str]) -> None:
    """Пустой запрос не идёт в базу и возвращает пустой список.

    Подсказка вызывается на каждое нажатие клавиши, в том числе когда поле
    только очистили.
    """
    response = await client.get(f"{ENDPOINT}suggest?q=", headers=as_user)

    assert response.status_code == 200
    assert response.json() == []
