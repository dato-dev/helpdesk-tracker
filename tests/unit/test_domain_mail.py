"""Разбор входящей почты (M13).

Три свойства, каждое из которых при небрежном решении ломает работу поддержки:
связь ответа с заявкой, отрезание цитаты и защита от почтовых петель.
"""

from __future__ import annotations

import pytest

from app.domain.mail import (
    MESSAGE_ID_PREFIX,
    REPLY_MARKER,
    authentication_passed,
    build_message_id,
    extract_notification_ids,
    is_automatic,
    normalize_subject,
    recipients,
    sender_address,
    strip_quoted,
)

DOMAIN = "helpdesk.example.com"


# --- Связь ответа с заявкой ---------------------------------------------------- #


def test_message_id_derived_from_notification() -> None:
    """Идентификатор выводится из номера уведомления, а не хранится отдельно.

    Хранение было бы второй копией того же факта, которую надо поддерживать в
    согласии с первой.
    """
    assert build_message_id(42, DOMAIN) == f"<{MESSAGE_ID_PREFIX}.42@{DOMAIN}>"


def test_notification_found_in_reply_header() -> None:
    """Ответ опознаётся по ``In-Reply-To``."""
    assert extract_notification_ids(build_message_id(42, DOMAIN), None) == [42]


def test_references_searched_whole() -> None:
    """Цепочка просматривается целиком.

    Клиенты выстраивают ``References`` по-разному, и нужный идентификатор может
    оказаться не последним.
    """
    chain = f"<a@other> {build_message_id(7, DOMAIN)} <b@other>"
    assert extract_notification_ids(None, chain) == [7]


def test_duplicates_collapse() -> None:
    """Один и тот же идентификатор в обоих заголовках учитывается однажды."""
    header = build_message_id(5, DOMAIN)
    assert extract_notification_ids(header, header) == [5]


def test_foreign_identifiers_ignored() -> None:
    """Чужие идентификаторы не принимаются за наши."""
    assert extract_notification_ids("<12345@gmail.com>", "<notify.9@evil.test>") == []


def test_missing_headers_give_nothing() -> None:
    """Письмо без ссылок на переписку — новое обращение, а не ответ."""
    assert extract_notification_ids(None, None) == []


# --- Тема ----------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Re: Не работает почта", "Не работает почта"),
        ("FW: Fwd: Re: Не работает почта", "Не работает почта"),
        ("Re[2]: Не работает почта", "Не работает почта"),
        ("Ответ: Не работает почта", "Не работает почта"),
        ("Не работает почта", "Не работает почта"),
    ],
)
def test_reply_prefixes_removed(raw: str, expected: str) -> None:
    """Префиксы ответа и пересылки убираются из темы.

    Связывать по теме всё равно нельзя — её правят и переводят, — но показывать
    «Re: Re: Fwd:» в заголовке заявки незачем.
    """
    assert normalize_subject(raw) == expected


def test_empty_subject_survives() -> None:
    """Письмо без темы не роняет разбор."""
    assert normalize_subject(None) == ""


# --- Отрезание цитаты ------------------------------------------------------------ #


def test_our_marker_cuts_everything_below() -> None:
    """Наш разделитель отрезает хвост целиком.

    Он однозначен: его ставим мы, и он не зависит ни от языка почтового клиента,
    ни от его версии.
    """
    body = f"Проверил, не помогло.\n\n{REPLY_MARKER}\nЗаявка #7\nОткрыть: ..."
    assert strip_quoted(body) == "Проверил, не помогло."


@pytest.mark.parametrize(
    "quote_header",
    [
        "On Mon, 1 Sep 2026 at 10:00, HelpDesk wrote:",
        "01.09.2026, 10:00, HelpDesk писал:",
        "-------- Original Message --------",
        "От кого: HelpDesk",
    ],
)
def test_client_quote_headers_recognised(quote_header: str) -> None:
    """Распространённые заголовки цитаты тоже отрезаются.

    Список неполон по своей природе, поэтому он лишь дополняет наш разделитель, а
    не заменяет его.
    """
    body = f"Не помогло.\n\n{quote_header}\n> Здравствуйте, попробуйте перезагрузить"
    assert strip_quoted(body) == "Не помогло."


def test_signature_cut() -> None:
    """Подпись по RFC 3676 отрезается."""
    assert strip_quoted("Спасибо!\n\n-- \nИван Иванов\nОтдел продаж") == "Спасибо!"


def test_trailing_quote_without_header_cut() -> None:
    """Хвост из цитируемых строк убирается и без заголовка перед ним."""
    assert strip_quoted("Готово.\n\n> предыдущее письмо\n> вторая строка") == "Готово."


def test_body_without_quote_unchanged() -> None:
    """Обычное письмо не портится."""
    body = "Здравствуйте!\nНе печатает принтер в 302 кабинете.\nПомогите, пожалуйста."
    assert strip_quoted(body) == body


def test_windows_line_endings_handled() -> None:
    """Перевод строки Windows не мешает разбору."""
    assert strip_quoted("Проверил.\r\n\r\n-- \r\nИван") == "Проверил."


# --- Защита от петель ------------------------------------------------------------- #


@pytest.mark.parametrize(
    "headers",
    [
        {"Auto-Submitted": "auto-replied"},
        {"Auto-Submitted": "auto-generated"},
        {"Precedence": "bulk"},
        {"X-Loop": "helpdesk@example.com"},
        {"List-Id": "<news.example.com>"},
        {"List-Unsubscribe": "<mailto:x@example.com>"},
    ],
)
def test_automatic_mail_detected(headers: dict[str, str]) -> None:
    """Служебное письмо распознаётся.

    Ответ на него создаёт петлю: автоответчик отвечает на наше уведомление, мы —
    на его ответ, и так до исчерпания квоты почтового сервера.
    """
    assert is_automatic(headers)


def test_human_mail_is_not_automatic() -> None:
    """Письмо человека автоматическим не считается.

    ``Auto-Submitted: no`` — это явное «отправлено вручную» (RFC 3834).
    """
    assert not is_automatic({"Auto-Submitted": "no", "From": "ivanov@example.com"})


def test_plain_mail_is_not_automatic() -> None:
    """Письмо без служебных заголовков проходит."""
    assert not is_automatic({"From": "ivanov@example.com", "Subject": "Не работает"})


def test_our_own_loop_marker_detected() -> None:
    """Наша же метка, вернувшаяся обратно, останавливает разбор."""
    assert is_automatic({"x-loop": "helpdesk@example.com"})


# --- Адреса ------------------------------------------------------------------------ #


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        ("Иван Иванов <Ivanov@Example.COM>", "ivanov@example.com"),
        ("ivanov@example.com", "ivanov@example.com"),
        ('"Иванов, Иван" <ivanov@example.com>', "ivanov@example.com"),
    ],
)
def test_sender_extracted(header: str, expected: str) -> None:
    """Адрес выделяется из заголовка с именем и кавычками."""
    assert sender_address(header) == expected


@pytest.mark.parametrize("header", [None, "", "Иван Иванов", "не адрес"])
def test_missing_sender_is_none(header: str | None) -> None:
    """Заголовок без адреса не превращается в мусорного отправителя."""
    assert sender_address(header) is None


def test_recipients_collected_from_both_headers() -> None:
    """Получатели собираются из ``To`` и ``Cc``."""
    found = recipients("Поддержка <help@example.com>", "Иван <ivanov@example.com>")
    assert found == ["help@example.com", "ivanov@example.com"]


# --- Подлинность отправителя --------------------------------------------------------- #


def test_verdict_absent_when_no_header() -> None:
    """Без заголовка вердикта нет.

    Значит, перед ящиком не стоит MTA, который проверяет SPF и DKIM: сами мы их
    не проверяем — у нас нет ни адреса источника, ни времени доставки.
    """
    assert authentication_passed(None) is None


@pytest.mark.parametrize(
    "header",
    ["mx.example.com; spf=pass smtp.mailfrom=example.com", "mx; dkim=pass header.d=example.com"],
)
def test_passing_verdict_accepted(header: str) -> None:
    """Успешная проверка принимается."""
    assert authentication_passed(header) is True


@pytest.mark.parametrize(
    "header",
    ["mx; spf=fail smtp.mailfrom=evil.test", "mx; dkim=fail", "mx; dmarc=fail"],
)
def test_failing_verdict_rejected(header: str) -> None:
    """Проваленная проверка отвергается: адрес в ``From`` подделывается тривиально."""
    assert authentication_passed(header) is False
