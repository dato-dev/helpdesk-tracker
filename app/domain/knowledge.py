"""Правила базы знаний (M14).

Здесь только то, что выражается без обращения к базе: кому статья видна, что
считать опубликованным, как свести результаты двух поисков в один список.

Обоснование устройства — [ADR-0013](../../docs/adr/0013-knowledge-base-and-search.md).
"""

from __future__ import annotations

import hashlib
import re
from enum import StrEnum

__all__ = [
    "RRF_K",
    "ArticleState",
    "Visibility",
    "content_hash",
    "fuse",
    "is_readable",
    "slugify",
    "snippet",
]


class Visibility(StrEnum):
    """Кому статья предназначена.

    Отделено от состояния намеренно: внутренняя статья существует и работает,
    просто не для заявителя, — а черновик не существует ни для кого, кроме
    редактора.
    """

    PUBLIC = "public"
    INTERNAL = "internal"


class ArticleState(StrEnum):
    """Состояние статьи в её жизненном цикле."""

    DRAFT = "draft"
    PUBLISHED = "published"
    ARCHIVED = "archived"


# Состояния, в которых статья участвует в поиске и подсказках. Архивная не
# участвует, но остаётся доступной по прямой ссылке: на неё уже могли сослаться.
SEARCHABLE_STATES = frozenset({ArticleState.PUBLISHED})


def is_readable(state: ArticleState, visibility: Visibility, *, is_staff: bool) -> bool:
    """Проверить, доступна ли статья читателю.

    Заявитель видит только опубликованные и публичные. Сотрудник видит всё:
    черновик — это его рабочий материал, а не чужая тайна.
    """
    if is_staff:
        return True
    return state is ArticleState.PUBLISHED and visibility is Visibility.PUBLIC


# Постоянная обратной суммы рангов. Шестьдесят — значение из исходной работы
# Cormack et al.; оно сглаживает разрыв между первым и вторым местом, не давая
# одному списку перебить другой единственным попаданием.
RRF_K = 60


def fuse(*rankings: list[int], k: int = RRF_K) -> list[int]:
    """Свести несколько ранжированных списков в один обратной суммой рангов.

    Складывать сами оценки нельзя: у полнотекстового поиска это ``ts_rank`` в
    своих единицах, у векторного — расстояние в своих, и сумма не значит
    ничего. Ранг же сопоставим по определению.

    Порядок при равной сумме определяется первым появлением: иначе результат
    зависел бы от порядка перебора словаря и менялся между запусками.
    """
    scores: dict[int, float] = {}
    order: dict[int, int] = {}

    for ranking in rankings:
        for position, key in enumerate(ranking, start=1):
            scores[key] = scores.get(key, 0.0) + 1.0 / (k + position)
            order.setdefault(key, len(order))

    return sorted(scores, key=lambda key: (-scores[key], order[key]))


# Символы, из которых собирается адрес статьи. Кириллица переводится в
# латиницу: адрес попадает в ссылки, письма и закладки, и процентное
# кодирование там читается плохо.
_TRANSLIT = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e",
    "ж": "zh", "з": "z", "и": "i", "й": "i", "к": "k", "л": "l", "м": "m",
    "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
    "ф": "f", "х": "h", "ц": "c", "ч": "ch", "ш": "sh", "щ": "sch", "ъ": "",
    "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
}  # fmt: skip

_SLUG_CLEANUP = re.compile(r"[^a-z0-9]+")

MAX_SLUG = 80


def slugify(title: str) -> str:
    """Собрать адрес статьи из её заголовка.

    Пустой результат — не ошибка вызывающего: заголовок мог состоять из одних
    знаков препинания. Уникальность обеспечивает вызывающий, добавляя суффикс.
    """
    lowered = title.strip().lower()
    transliterated = "".join(_TRANSLIT.get(char, char) for char in lowered)
    return _SLUG_CLEANUP.sub("-", transliterated).strip("-")[:MAX_SLUG]


# Длина выдержки в подсказке. Больше не помещается в подсказку под полем ввода,
# меньше не даёт понять, о чём статья.
MAX_SNIPPET = 200


def snippet(body: str, limit: int = MAX_SNIPPET) -> str:
    """Собрать выдержку из начала статьи.

    Обрезается по границе слова: оборванное посередине слово читается как
    ошибка отображения.
    """
    text = " ".join(body.split())
    if len(text) <= limit:
        return text

    cut = text[:limit]
    boundary = cut.rfind(" ")
    return (cut[:boundary] if boundary > 0 else cut).rstrip(" ,.;:") + "…"


def content_hash(title: str, body: str) -> str:
    """Отпечаток текста, по которому считается вектор.

    Отвечает на единственный вопрос: «посчитан ли вектор по этому самому
    тексту». Сравнение отметок времени на него не отвечает — любая запись в
    строку двигает ``updated_at``, включая запись самого вектора, и запись
    вечно выглядела бы устаревшей.

    Годится не только статье: заявка складывает так же тему с описанием (M14).
    Первый аргумент — заголовок, второй — тело, а чем они являются, функции
    знать незачем.

    SHA-256 не ради стойкости, а ради отсутствия коллизий на текстах: здесь он
    играет роль сравнения, а не подписи.
    """
    return hashlib.sha256(f"{title}\n\n{body}".encode()).hexdigest()
