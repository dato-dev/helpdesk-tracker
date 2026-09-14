"""Правила базы знаний (M14).

Ни базы, ни сети: проверяется то, что решает, кому статья видна и в каком
порядке выстраиваются результаты двух разных поисков.
"""

from __future__ import annotations

import pytest

from app.domain.knowledge import (
    MAX_SLUG,
    MAX_SNIPPET,
    ArticleState,
    Visibility,
    fuse,
    is_readable,
    slugify,
    snippet,
)

# --- Кому статья видна --------------------------------------------------------- #


def test_requester_sees_published_public() -> None:
    """Заявителю доступна опубликованная публичная статья."""
    assert is_readable(ArticleState.PUBLISHED, Visibility.PUBLIC, is_staff=False)


def test_requester_does_not_see_internal() -> None:
    """Внутренняя статья заявителю не видна.

    Она существует и работает — просто не для него: там пишут про обходные
    пути и незакрытые проблемы.
    """
    assert not is_readable(ArticleState.PUBLISHED, Visibility.INTERNAL, is_staff=False)


@pytest.mark.parametrize("state", [ArticleState.DRAFT, ArticleState.ARCHIVED])
def test_requester_does_not_see_unpublished(state: ArticleState) -> None:
    """Неопубликованная статья не видна заявителю ни в каком виде."""
    assert not is_readable(state, Visibility.PUBLIC, is_staff=False)


@pytest.mark.parametrize("state", list(ArticleState))
@pytest.mark.parametrize("visibility", list(Visibility))
def test_staff_sees_everything(state: ArticleState, visibility: Visibility) -> None:
    """Сотруднику доступно всё: черновик — его рабочий материал."""
    assert is_readable(state, visibility, is_staff=True)


# --- Слияние двух поисков -------------------------------------------------------- #


def test_common_result_wins() -> None:
    """Найденное обоими поисками поднимается выше.

    В этом и смысл слияния: совпадение и по словам, и по смыслу — более
    надёжный признак, чем уверенная победа в одном списке.
    """
    assert fuse([1, 2, 3], [3, 4, 5])[0] == 3


def test_single_ranking_keeps_its_order() -> None:
    """Один список остаётся в своём порядке."""
    assert fuse([7, 8, 9]) == [7, 8, 9]


def test_no_rankings_give_nothing() -> None:
    """Пустой ввод — пустой ответ, а не ошибка."""
    assert fuse() == []
    assert fuse([], []) == []


def test_ties_broken_by_first_appearance() -> None:
    """При равной сумме побеждает встреченный раньше.

    Иначе порядок зависел бы от перебора словаря и менялся между запусками —
    отказ, который не воспроизводится.
    """
    assert fuse([1], [2]) == [1, 2]
    assert fuse([2], [1]) == [2, 1]


def test_scores_are_not_summed_directly() -> None:
    """Победа в одном списке не перебивает присутствие в обоих.

    Первое место в одном даёт 1/61; второе и третье в двух — 1/62 + 1/63,
    что больше. Складывать сами оценки поиска нельзя: они в разных единицах.
    """
    assert fuse([10, 20], [30, 20]) == [20, 10, 30]


# --- Адрес статьи ----------------------------------------------------------------- #


def test_russian_title_becomes_latin_slug() -> None:
    """Кириллица переводится в латиницу.

    Адрес попадает в ссылки, письма и закладки, а процентное кодирование там
    читается плохо.
    """
    assert slugify("Настройка печати") == "nastroika-pechati"


def test_punctuation_and_case_dropped() -> None:
    """Знаки препинания и регистр в адрес не попадают."""
    assert slugify("  Как ПОДКЛЮЧИТЬ принтер?!  ") == "kak-podklyuchit-printer"


def test_slug_is_bounded() -> None:
    """Длинный заголовок обрезается: адрес не бесконечен."""
    assert len(slugify("очень длинный заголовок " * 20)) <= MAX_SLUG


def test_punctuation_only_title_gives_empty_slug() -> None:
    """Заголовок из одних знаков даёт пустой адрес.

    Это не ошибка разбора: подставить запасное значение — забота вызывающего,
    который знает про уникальность.
    """
    assert slugify("!!! ???") == ""


# --- Выдержка --------------------------------------------------------------------- #


def test_short_body_kept_whole() -> None:
    """Короткий текст остаётся целиком, без многоточия."""
    assert snippet("Перезагрузите принтер.") == "Перезагрузите принтер."


def test_long_body_cut_at_word_boundary() -> None:
    """Длинный текст обрезается по границе слова.

    Оборванное посередине слово читается как ошибка отображения.
    """
    result = snippet("слово " * 100)

    assert len(result) <= MAX_SNIPPET + 1
    assert result.endswith("…")
    assert "сло…" not in result


def test_whitespace_collapsed() -> None:
    """Переводы строк и отступы схлопываются: выдержка идёт одной строкой."""
    assert snippet("первая\n\n   вторая\tтретья") == "первая вторая третья"
