"""Полнотекстовый поиск по базе знаний (M14).

Поиск обеспечивает СУБД, а не код приложения: ``to_tsvector`` и русский
стеммер есть только в PostgreSQL. Поэтому тесты здесь, а не среди быстрых.

Стеммер Snowball уверенно сводит склонение внутри части речи («пароля» →
«пароль»), но не переход между частями речи («печать» → `печа`, «печати» →
`печат`, «печатает» → `печата`). Это и проверяется ниже — в обе стороны:
пробел в лексическом поиске не менее важен, чем его сила, потому что закрывать
его придётся семантическим.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from sqlalchemy import text

from app.domain.knowledge import ArticleState, Visibility
from app.repositories import knowledge as repo
from tests import factories

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

pytestmark = pytest.mark.integration


async def _articles(db: AsyncSession) -> None:
    """Наполнить базу знаний несколькими статьями."""
    await factories.create_article(
        db,
        title="Настройка печати на сетевом принтере",
        body="Откройте «Параметры», выберите «Принтеры и сканеры», нажмите «Добавить».",
    )
    await factories.create_article(
        db,
        title="Восстановление пароля",
        body="Нажмите «Забыли пароль» на странице входа и следуйте инструкции из письма.",
    )
    await factories.create_article(
        db,
        title="Подключение к корпоративной сети",
        body="Для доступа к внутренним ресурсам используйте VPN-клиент.",
    )
    await db.flush()


@pytest.mark.parametrize("query", ["принтеры", "принтером", "принтера"])
async def test_declension_finds_the_article(pg_session: AsyncSession, query: str) -> None:
    """Другой падеж находит статью.

    Ради этого полнотекстовый поиск и заведён: поиск подстрокой здесь бессилен,
    общих подстрок у «принтером» и «принтере» достаточно случайно.
    """
    await _articles(pg_session)

    found = await repo.search(pg_session, query, is_staff=True)

    assert [item.title for item in found] == ["Настройка печати на сетевом принтере"]


async def test_stemmer_does_not_cross_parts_of_speech(pg_session: AsyncSession) -> None:
    """Переход между частями речи стеммеру не даётся — и это фиксируется.

    «печатает» даёт основу `печата`, «печати» — `печат`, «печать» — `печа`:
    три разные. Snowball разбирает окончания, а не словообразование.

    Тест закрепляет ограничение, а не желаемое: именно его закрывает
    семантический поиск, и без этой записи гибридный поиск выглядел бы
    перестраховкой.
    """
    await _articles(pg_session)

    assert await repo.search(pg_session, "не печатает", is_staff=True) == []


async def test_title_outweighs_body(pg_session: AsyncSession) -> None:
    """Совпадение в заголовке поднимает статью выше совпадения в теле.

    Заголовок помечен весом «A», тело — «B»: упоминание в середине текста
    почти всегда значит меньше.
    """
    await factories.create_article(
        pg_session, title="Пароль", body="Общие сведения о входе в систему."
    )
    await factories.create_article(
        pg_session,
        title="Инструкция для новых сотрудников",
        body="Получите учётную запись, затем смените пароль при первом входе.",
    )
    await pg_session.flush()

    found = await repo.search(pg_session, "пароль", is_staff=True)

    assert found[0].title == "Пароль"


async def test_search_uses_the_index(pg_session: AsyncSession) -> None:
    """Запрос идёт по индексу, а не последовательным просмотром.

    Выражение в индексе и в запросе должно совпадать посимвольно; расхождение
    заметно только под нагрузкой, поэтому проверяется планом.
    """
    await _articles(pg_session)
    # Планировщик выбирает индекс, только когда считает его выгодным; на трёх
    # строках он предпочтёт просмотр. Отключаем его явно — проверяется
    # применимость индекса, а не решение планировщика.
    await pg_session.execute(text("SET LOCAL enable_seqscan = off"))

    plan = await pg_session.execute(
        text(
            "EXPLAIN SELECT id FROM kb_articles WHERE ("
            "setweight(to_tsvector('russian', coalesce(title, '')), 'A') || "
            "setweight(to_tsvector('russian', coalesce(body, '')), 'B')"
            ") @@ websearch_to_tsquery('russian', 'принтер')"
        )
    )
    assert "ix_kb_articles_fts" in "\n".join(row[0] for row in plan)


async def test_unpublished_is_not_searchable(pg_session: AsyncSession) -> None:
    """Черновик не находится даже сотрудником.

    Он не существует для читателя: показать его в поиске значило бы предложить
    недописанный ответ.
    """
    await factories.create_article(
        pg_session,
        title="Черновик про принтеры",
        body="Текст ещё не готов.",
        state=ArticleState.DRAFT,
    )
    await pg_session.flush()

    assert await repo.search(pg_session, "принтер", is_staff=True) == []


async def test_internal_hidden_from_requester(pg_session: AsyncSession) -> None:
    """Внутренняя статья не находится заявителем, но находится сотрудником."""
    await factories.create_article(
        pg_session,
        title="Обходной путь при отказе принтера",
        body="Пока не починили, отправляйте на принтер в 302.",
        visibility=Visibility.INTERNAL,
    )
    await pg_session.flush()

    assert await repo.search(pg_session, "принтер", is_staff=False) == []
    assert len(await repo.search(pg_session, "принтер", is_staff=True)) == 1


async def test_phrase_search_supported(pg_session: AsyncSession) -> None:
    """Кавычки задают точную фразу.

    Синтаксис ``websearch_to_tsquery`` знаком по поисковикам, и объяснять его
    пользователю не требуется.
    """
    await _articles(pg_session)

    assert await repo.search(pg_session, '"корпоративной сети"', is_staff=True)
    assert await repo.search(pg_session, '"сети корпоративной"', is_staff=True) == []


async def test_negation_supported(pg_session: AsyncSession) -> None:
    """Минус исключает слово."""
    await _articles(pg_session)

    found = await repo.search(pg_session, "подключение -сеть", is_staff=True)

    assert [item.title for item in found] == []


@pytest.mark.parametrize("query", ["!!!", "((", "a & | b", "'", "\\", "&&&"])
async def test_broken_query_does_not_crash(pg_session: AsyncSession, query: str) -> None:
    """Испорченный запрос не роняет поиск.

    ``to_tsquery`` возбудил бы на этом ошибку, а строку сюда вводит человек —
    и получил бы 500 вместо пустого результата.
    """
    await _articles(pg_session)

    assert await repo.search(pg_session, query, is_staff=True) == []


async def test_limit_respected(pg_session: AsyncSession) -> None:
    """Предел выдачи соблюдается."""
    for number in range(5):
        await factories.create_article(
            pg_session, title=f"Принтер номер {number}", body="Про принтеры."
        )
    await pg_session.flush()

    assert len(await repo.search(pg_session, "принтер", is_staff=True, limit=2)) == 2
