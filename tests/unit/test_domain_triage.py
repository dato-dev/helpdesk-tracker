"""Правила голосования и оценки качества классификатора (M14).

Здесь проверяется не то, насколько хорошо классификатор угадывает — это зависит
от модели и от архива и меряется на корпусе, — а то, когда он **отказывается**
отвечать. Отказ и есть главное правило: ниже порога решение принимает человек.
"""

from __future__ import annotations

import pytest

from app.domain.triage import MIN_NEIGHBOURS, Neighbour, evaluate, vote

# Порог, при котором голосование ничего не отсекает: удобен, когда проверяется
# сам выбор победителя, а не отказ.
ANY = 0.0


def _near(*values: int) -> list[Neighbour[int]]:
    """Соседи на одинаковом небольшом расстоянии."""
    return [Neighbour(value, 0.1) for value in values]


# --- Выбор победителя ------------------------------------------------------------- #


def test_majority_wins() -> None:
    """Побеждает значение большинства соседей."""
    result = vote(_near(7, 7, 3, 7, 3), threshold=ANY)

    assert result is not None
    assert result.value == 7
    assert result.support == 3
    assert result.total == 5


def test_closer_neighbour_weighs_more() -> None:
    """Ближний сосед перевешивает двух дальних.

    Иначе классификатор считал бы голоса, а не сходство: две едва похожие
    заявки забивали бы одну почти совпадающую.
    """
    neighbours = [
        Neighbour(1, 0.02),
        Neighbour(2, 0.95),
        Neighbour(2, 0.98),
    ]

    result = vote(neighbours, threshold=ANY)

    assert result is not None
    assert result.value == 1


def test_confidence_is_share_of_votes() -> None:
    """Уверенность — доля веса победителя, а не расстояние до ближайшего."""
    result = vote(_near(1, 1, 2), threshold=ANY)

    assert result is not None
    assert result.confidence == pytest.approx(2 / 3)


def test_unanimous_neighbours_give_full_confidence() -> None:
    """Согласные соседи дают уверенность единица."""
    result = vote(_near(4, 4, 4), threshold=ANY)

    assert result is not None
    assert result.confidence == pytest.approx(1.0)


def test_tie_goes_to_the_nearest() -> None:
    """При равенстве весов побеждает более близкий сосед.

    Соседи приходят отсортированными по расстоянию, поэтому побеждает
    встреченный раньше. Без этого правила исход зависел бы от перебора словаря
    и менялся между запусками — классификатор стал бы невоспроизводимым.
    """
    neighbours = [Neighbour(1, 0.3), Neighbour(2, 0.3), Neighbour(3, 0.9)]

    result = vote(neighbours, threshold=ANY)

    assert result is not None
    assert result.value == 1


# --- Отказ отвечать --------------------------------------------------------------- #


def test_below_threshold_decides_human() -> None:
    """Ниже порога уверенности предложения нет.

    Это штатный исход, а не ошибка: порог для того и нужен.
    """
    assert vote(_near(1, 2, 3), threshold=0.6) is None


@pytest.mark.parametrize("count", range(MIN_NEIGHBOURS))
def test_too_few_neighbours_decide_nothing(count: int) -> None:
    """Меньше трёх соседей — не голосование, а совпадение.

    Предлагать категорию по одной похожей заявке значит выдавать случайность за
    закономерность.
    """
    assert vote(_near(*([1] * count)), threshold=ANY) is None


def test_opposite_neighbours_do_not_vote() -> None:
    """Сосед с расстоянием больше единицы веса не имеет.

    Косинусное расстояние выше единицы означает противоположное направление:
    такой «сосед» не просто далёк, он про другое.
    """
    assert vote([Neighbour(1, 1.4), Neighbour(2, 1.9), Neighbour(3, 1.2)], threshold=ANY) is None


def test_exact_match_does_not_break_weights() -> None:
    """Точное совпадение не роняет расчёт.

    Обратное расстояние как вес делилось бы здесь на ноль — одна из причин, по
    которой вес считается как ``1 - distance``.
    """
    result = vote([Neighbour(1, 0.0), Neighbour(1, 0.0), Neighbour(2, 0.5)], threshold=ANY)

    assert result is not None
    assert result.value == 1


# --- Оценка качества --------------------------------------------------------------- #


def test_quality_counts_hits_and_misses() -> None:
    """Точность и полнота считаются по каждой категории отдельно."""
    quality = evaluate([(1, 1), (1, 1), (1, 2), (2, 2), (3, None)])

    assert quality.total == 5
    assert quality.answered == 4
    assert quality.correct == 3
    assert quality.per_class[1].precision == pytest.approx(1.0)
    assert quality.per_class[1].recall == pytest.approx(2 / 3)
    assert quality.per_class[2].precision == pytest.approx(0.5)


def test_silence_is_not_a_mistake() -> None:
    """Отказ отвечать не входит в точность ни числителем, ни знаменателем.

    Иначе классификатор, честно промолчавший на незнакомой заявке, выглядел бы
    хуже того, который наугад назвал категорию.
    """
    quality = evaluate([(1, 1), (1, None), (1, None)])

    assert quality.per_class[1].precision == pytest.approx(1.0)
    assert quality.accuracy == pytest.approx(1.0)


def test_coverage_is_separate_from_accuracy() -> None:
    """Покрытие и точность — разные величины.

    Классификатор, уверенно отвечающий на треть заявок, и классификатор,
    отвечающий с той же точностью на все, одной метрикой неразличимы.
    """
    quality = evaluate([(1, 1), (1, None), (1, None)])

    assert quality.coverage == pytest.approx(1 / 3)
    assert quality.accuracy == pytest.approx(1.0)


def test_empty_sample_does_not_divide_by_zero() -> None:
    """Пустая выборка не роняет расчёт.

    На чистой установке архива нет, а команда оценки должна отвечать, а не
    падать.
    """
    quality = evaluate([])

    assert quality.total == 0
    assert quality.coverage == 0.0
    assert quality.accuracy == 0.0


def test_never_predicted_category_has_zero_recall() -> None:
    """Категория, которую классификатор ни разу не назвал, имеет нулевую полноту."""
    quality = evaluate([(1, 2), (1, 2), (1, 2)])

    assert quality.per_class[1].recall == 0.0
    assert quality.per_class[1].f1 == 0.0
