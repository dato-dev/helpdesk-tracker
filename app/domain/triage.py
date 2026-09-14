"""Правила автоматического триажа (M14).

**Классификатор — это архив.** Категория и приоритет предлагаются голосованием
k ближайших по смыслу закрытых заявок. Отдельной обученной модели нет и не
нужно: у службы поддержки уже есть размеченный корпус — закрытые заявки с
проставленными людьми категориями, — и он пополняется сам.

Отсюда и свойства, которых у обученной модели не было бы даром: предложение
всегда объяснимо (вот три похожие заявки, по которым оно сделано), оно
обновляется с каждой закрытой заявкой без переобучения, и его нечему устареть.

**Уверенность — доля голосов победителя, а не расстояние.** Расстояние говорит,
насколько похожа ближайшая заявка; доля голосов — насколько соседи согласны
между собой. Для решения «принимать ли предложение» важно второе: одна очень
похожая заявка среди четырёх непохожих — повод показать её человеку, а не
проставить категорию.
"""

from __future__ import annotations

from dataclasses import dataclass

__all__ = [
    "MIN_NEIGHBOURS",
    "ClassQuality",
    "Neighbour",
    "Quality",
    "Suggestion",
    "evaluate",
    "vote",
]

# Меньше трёх соседей — не голосование, а совпадение. Предлагать по одной
# похожей заявке значит выдавать случайность за закономерность.
MIN_NEIGHBOURS = 3


@dataclass(frozen=True, slots=True)
class Neighbour[T]:
    """Похожая заявка: чем она размечена и насколько близка.

    ``distance`` — косинусное расстояние: ноль означает совпадение,
    единица — отсутствие сходства.
    """

    value: T
    distance: float


@dataclass(frozen=True, slots=True)
class Suggestion[T]:
    """Предложение классификатора.

    ``support`` — сколько соседей проголосовало за победителя из скольких.
    Показывается человеку вместе с самим предложением: «3 из 5 похожих заявок»
    объясняет решение лучше, чем «уверенность 0.62».
    """

    value: T
    confidence: float
    support: int
    total: int


def vote[T](neighbours: list[Neighbour[T]], *, threshold: float) -> Suggestion[T] | None:
    """Выбрать значение голосованием соседей, взвешенным по близости.

    ``None`` означает «решает человек»: соседей слишком мало либо они не
    согласны между собой настолько, чтобы предлагать что-то всерьёз. Это
    штатный исход, а не отказ — порог для того и нужен.

    Вес голоса — ``1 - distance``: ближний сосед весит больше дальнего, но не
    затыкает его совсем. Обратное расстояние (``1/distance``) давало бы почти
    диктатуру ближайшего и деление на ноль на точном совпадении.
    """
    if len(neighbours) < MIN_NEIGHBOURS:
        return None

    weights: dict[T, float] = {}
    counts: dict[T, int] = {}
    order: dict[T, int] = {}

    for neighbour in neighbours:
        # Отрицательный вес невозможен: расстояние больше единицы означает
        # противоположные направления, и такой сосед не голосует вовсе.
        weight = max(0.0, 1.0 - neighbour.distance)
        weights[neighbour.value] = weights.get(neighbour.value, 0.0) + weight
        counts[neighbour.value] = counts.get(neighbour.value, 0) + 1
        order.setdefault(neighbour.value, len(order))

    total_weight = sum(weights.values())
    if total_weight <= 0:
        return None

    # При равенстве весов побеждает встреченный раньше, то есть более близкий:
    # соседи приходят отсортированными по расстоянию. Иначе исход зависел бы
    # от перебора словаря и менялся между запусками.
    winner = min(weights, key=lambda value: (-weights[value], order[value]))
    confidence = weights[winner] / total_weight

    if confidence < threshold:
        return None

    return Suggestion(
        value=winner,
        confidence=confidence,
        support=counts[winner],
        total=len(neighbours),
    )


@dataclass(frozen=True, slots=True)
class ClassQuality:
    """Качество предсказаний для одной категории.

    ``support`` — сколько заявок этой категории было в выборке на самом деле,
    ``predicted`` — сколько раз классификатор её назвал, ``hits`` — сколько раз
    попал.
    """

    support: int
    predicted: int
    hits: int

    @property
    def precision(self) -> float:
        """Доля попаданий среди названных.

        Ни одного предсказания — точность единица, а не ноль: классификатор,
        который промолчал, не ошибся ни разу. Ноль здесь означал бы, что
        молчание хуже неверного ответа, а это не так.
        """
        if self.predicted == 0:
            return 1.0
        return self.hits / self.predicted

    @property
    def recall(self) -> float:
        """Доля найденных среди тех, что были."""
        if self.support == 0:
            return 0.0
        return self.hits / self.support

    @property
    def f1(self) -> float:
        """Гармоническое среднее точности и полноты."""
        total = self.precision + self.recall
        if total == 0:
            return 0.0
        return 2 * self.precision * self.recall / total


@dataclass(frozen=True, slots=True)
class Quality:
    """Итог оценки на отложенной выборке.

    ``coverage`` считается отдельно от ``accuracy`` намеренно: классификатор,
    уверенно отвечающий на десятую часть заявок, и классификатор, отвечающий с
    той же точностью на все, — разные системы, и одной метрикой они
    неразличимы.
    """

    total: int
    answered: int
    correct: int
    per_class: dict[int, ClassQuality]

    @property
    def coverage(self) -> float:
        """Доля заявок, для которых уверенности хватило на предложение."""
        if self.total == 0:
            return 0.0
        return self.answered / self.total

    @property
    def accuracy(self) -> float:
        """Доля совпавших с итоговой среди тех, где предложение было.

        Именно эта величина отвечает на вопрос из задания: «доля заявок, для
        которых предложенная категория совпала с итоговой». Заявки, где
        классификатор промолчал, в знаменатель не входят — по ним решение
        принимал человек, и приписывать их классификатору нечестно в обе
        стороны.
        """
        if self.answered == 0:
            return 0.0
        return self.correct / self.answered


def evaluate(cases: list[tuple[int, int | None]]) -> Quality:
    """Свести пары «истинная категория, предложенная» в метрики качества.

    ``None`` во втором элементе означает «классификатор промолчал»: это не
    ошибка и не попадание, а отказ отвечать, и в точность по категориям он не
    входит ни числителем, ни знаменателем.
    """
    support: dict[int, int] = {}
    predicted: dict[int, int] = {}
    hits: dict[int, int] = {}

    answered = 0
    correct = 0

    for actual, guess in cases:
        support[actual] = support.get(actual, 0) + 1
        if guess is None:
            continue
        answered += 1
        predicted[guess] = predicted.get(guess, 0) + 1
        if guess == actual:
            correct += 1
            hits[guess] = hits.get(guess, 0) + 1

    labels = sorted(set(support) | set(predicted))
    return Quality(
        total=len(cases),
        answered=answered,
        correct=correct,
        per_class={
            label: ClassQuality(
                support=support.get(label, 0),
                predicted=predicted.get(label, 0),
                hits=hits.get(label, 0),
            )
            for label in labels
        },
    )
