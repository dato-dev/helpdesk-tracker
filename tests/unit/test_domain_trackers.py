"""Правила связи заявки с задачей трекера (M12).

Ни базы, ни сети: проверяется то, что решает, куда уедет заявка после закрытия
задачи и не зациклится ли синхронизация.
"""

from __future__ import annotations

import pytest

from app.domain.tickets import TicketStatusCode
from app.domain.trackers import (
    MAX_TITLE,
    LinkState,
    build_reference,
    find_ticket_ids,
    is_echo,
    issue_body,
    issue_title,
    proposed_status,
    search_query,
)

URL = "https://helpdesk.example.com/tickets/42"


# --- Ссылка на заявку ------------------------------------------------------- #


def test_reference_is_built_from_number() -> None:
    """Ссылка выводится из номера, а не хранится отдельно."""
    assert build_reference(123) == "HD-123"


def test_reference_found_in_text() -> None:
    """Ссылка опознаётся в описании задачи или ветки."""
    assert find_ticket_ids("Closes HD-123") == [123]


def test_several_references_keep_order() -> None:
    """Несколько ссылок возвращаются в порядке появления."""
    assert find_ticket_ids("Чинит HD-7 и заодно HD-3") == [7, 3]


def test_duplicate_reference_counted_once() -> None:
    """Один номер в заголовке и в описании заводит одну связь."""
    assert find_ticket_ids("HD-5 в заголовке", "и HD-5 в описании") == [5]


@pytest.mark.parametrize("text", ["SHD-12", "HD-", "HD-abc", "xHD-3", "HD_9"])
def test_foreign_text_is_not_a_reference(text: str) -> None:
    """Похожий, но чужой текст за ссылку не принимается.

    Границы слова обязательны: без них префикс находился бы внутри чужих
    идентификаторов, и синхронизация цеплялась бы к посторонним задачам.
    """
    assert find_ticket_ids(text) == []


def test_absurdly_long_number_ignored() -> None:
    """Нереальный номер отбрасывается до обращения к базе."""
    assert find_ticket_ids("HD-99999999999999999999999") == []


def test_missing_text_gives_nothing() -> None:
    """Пустое описание — не ошибка: задачу могли завести без него."""
    assert find_ticket_ids(None, "") == []


def test_search_query_matches_reference() -> None:
    """Запрос поиска — та же ссылка.

    По нему задача находится в трекере, когда связь в базе потерялась, а
    операция повторяется.
    """
    assert search_query(42) == build_reference(42)


# --- Заголовок и описание задачи ---------------------------------------------- #


def test_title_carries_reference_and_subject() -> None:
    """В заголовке — номер заявки и её тема."""
    assert issue_title(42, "Не печатает принтер") == "HD-42 Не печатает принтер"


def test_title_fits_the_shortest_limit() -> None:
    """Длинная тема обрезается до предела, принятого всеми тремя трекерами.

    Иначе задача отвергалась бы при создании — то есть уже в очереди, после
    нажатия кнопки, и с причиной, видимой только в журнале воркера.
    """
    assert len(issue_title(42, "о" * 500)) == MAX_TITLE


def test_body_keeps_link_and_reference() -> None:
    """В описании есть и адрес заявки, и метка для поиска."""
    text = issue_body(42, "Не печатает с утра", URL)
    assert URL in text
    assert "HD-42" in text
    assert text.startswith("Не печатает с утра")


# --- Что предлагает состояние задачи -------------------------------------------- #


@pytest.mark.parametrize("state", [LinkState.CLOSED, LinkState.MERGED])
def test_completed_task_proposes_resolved(state: LinkState) -> None:
    """Завершённая задача предлагает `resolved`, а не `closed`.

    Разработчик знает, что починил; знает ли это заявитель — вопрос отдельный.
    Закрытие остаётся за человеком.
    """
    assert proposed_status(state, current=TicketStatusCode.IN_PROGRESS) is TicketStatusCode.RESOLVED


@pytest.mark.parametrize("current", [TicketStatusCode.RESOLVED, TicketStatusCode.CLOSED])
def test_no_proposal_when_already_there(current: TicketStatusCode) -> None:
    """Заявке, уже дошедшей до конца, предлагать нечего.

    Иначе каждый повтор вебхука писал бы в журнал изменение, которого не было.
    """
    assert proposed_status(LinkState.CLOSED, current=current) is None


def test_reopened_task_returns_ticket_to_work() -> None:
    """Переоткрытая задача возвращает решённую заявку в работу."""
    proposal = proposed_status(LinkState.OPEN, current=TicketStatusCode.RESOLVED)
    assert proposal is TicketStatusCode.IN_PROGRESS


def test_reopened_task_does_not_revive_closed_ticket() -> None:
    """Закрытую заявку внешняя система не воскрешает.

    Заявитель её подтвердил; переоткрытие задачи у разработчика — про работу,
    а не про обращение.
    """
    assert proposed_status(LinkState.OPEN, current=TicketStatusCode.CLOSED) is None


@pytest.mark.parametrize("current", [TicketStatusCode.NEW, TicketStatusCode.IN_PROGRESS])
def test_open_task_changes_nothing(current: TicketStatusCode) -> None:
    """Открытая задача сама по себе ничего не меняет."""
    assert proposed_status(LinkState.OPEN, current=current) is None


@pytest.mark.parametrize("state", [LinkState.PENDING, LinkState.UNKNOWN])
def test_unknown_state_proposes_nothing(state: LinkState) -> None:
    """Пока состояние неизвестно, заявку не трогают."""
    assert proposed_status(state, current=TicketStatusCode.IN_PROGRESS) is None


# --- Защита от петли ------------------------------------------------------------ #


def test_own_action_recognised() -> None:
    """Своё же действие, вернувшееся вебхуком, распознаётся."""
    assert is_echo("bot-17", our_account_id="bot-17")


def test_other_author_is_not_echo() -> None:
    """Действие человека эхом не считается."""
    assert not is_echo("developer-4", our_account_id="bot-17")


@pytest.mark.parametrize(("author", "ours"), [(None, "bot-17"), ("bot-17", None), (None, None)])
def test_unknown_authorship_is_not_echo(author: str | None, ours: str | None) -> None:
    """Без обоих идентификаторов вывод не делается.

    Считать неизвестное эхом значило бы молча терять события, а это отказ,
    которого не видно: синхронизация просто перестаёт работать.
    """
    assert not is_echo(author, our_account_id=ours)
