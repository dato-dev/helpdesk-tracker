"""Разбор входящей почты.

Модуль ограничен стандартной библиотекой: отрезание цитат, распознавание
служебных писем и разбор ссылок на предыдущие сообщения — чистые функции, и
проверяются они на строках, без почтового сервера.

Три задачи, каждая из которых при небрежном решении ломает работу поддержки:

* **связать ответ с заявкой.** По теме письма — нельзя: пользователи её правят,
  переводят, а почтовые клиенты дописывают «Re:» на своём языке. Связь идёт по
  ``Message-ID``, который мы сами и проставили в исходящем уведомлении.
* **отрезать цитату.** Иначе каждый ответ тянет за собой всю переписку, и через
  три письма комментарий занимает экран.
* **не зациклиться.** Автоответчик на той стороне отвечает на наше уведомление,
  мы отвечаем на его ответ — и так до исчерпания квоты почтового сервера.
"""

from __future__ import annotations

import re
from email.utils import getaddresses, parseaddr

# Строка-разделитель в исходящем письме. Всё, что ниже неё, при ответе
# отрезается целиком: это самый надёжный признак — он наш, а не почтового
# клиента, и не зависит ни от языка, ни от версии.
REPLY_MARKER = "--- Отвечайте выше этой строки ---"

# Домен идентификаторов исходящих сообщений. Значение подставляется в
# ``Message-ID``, а по нему потом опознаётся ответ.
MESSAGE_ID_PREFIX = "helpdesk-notify"

_MESSAGE_ID = re.compile(rf"<{MESSAGE_ID_PREFIX}\.(\d+)@[^>]+>")

# Признаки автоматических писем. Ответ на любое из них создаёт петлю:
# автоответчик отвечает на наше уведомление, мы — на его ответ.
_AUTO_SUBMITTED_MANUAL = "no"
_BULK_PRECEDENCE = frozenset({"bulk", "list", "junk", "auto_reply"})

# Начало цитаты в распространённых почтовых клиентах. Список неполон по своей
# природе — поэтому он лишь дополняет разделитель выше, а не заменяет его.
_QUOTE_HEADERS = (
    re.compile(r"^\s*On .+ wrote:\s*$", re.IGNORECASE),
    re.compile(r"^\s*\d{1,2}[./]\d{1,2}[./]\d{2,4}.*(писал|wrote)", re.IGNORECASE),
    re.compile(r"^\s*«.+»\s*,.*(писал|wrote)", re.IGNORECASE),
    re.compile(r"^\s*-{2,}\s*(Original Message|Пересылаемое сообщение)", re.IGNORECASE),
    re.compile(r"^\s*От кого:\s*", re.IGNORECASE),
    re.compile(r"^\s*From:\s*.+<.+>", re.IGNORECASE),
)

# Разделитель подписи по RFC 3676 §4.3: строка из двух дефисов и пробела.
_SIGNATURE = re.compile(r"^--\s?$")

# Префиксы ответа и пересылки в темах: латиница и кириллица, с необязательным
# счётчиком вида «Re[2]:», который добавляют некоторые клиенты.
_SUBJECT_PREFIX = re.compile(r"^\s*(re|fwd?|ответ|пересылка)\s*(\[\d+\])?\s*:\s*", re.IGNORECASE)


def build_message_id(notification_id: int, domain: str) -> str:
    """Собрать ``Message-ID`` исходящего уведомления.

    Идентификатор выводится из номера уведомления, а не хранится отдельно:
    сохранять его в базе означало бы вторую копию того же факта, которую надо
    поддерживать в согласии с первой.
    """
    return f"<{MESSAGE_ID_PREFIX}.{notification_id}@{domain}>"


def extract_notification_ids(*headers: str | None) -> list[int]:
    """Найти номера наших уведомлений в заголовках ссылок на переписку.

    Просматриваются ``In-Reply-To`` и ``References`` целиком: клиенты
    выстраивают цепочку по-разному, и нужный идентификатор может оказаться не
    последним.
    """
    found: list[int] = []
    for header in headers:
        if not header:
            continue
        for match in _MESSAGE_ID.finditer(header):
            number = int(match.group(1))
            if number not in found:
                found.append(number)
    return found


def is_automatic(headers: dict[str, str]) -> bool:
    """Определить, что письмо отправлено автоматом.

    Отвечать на такое нельзя: на той стороне никто не читает, а наш ответ
    вызовет следующий автоответ.
    """
    lowered = {key.lower(): (value or "").strip().lower() for key, value in headers.items()}

    submitted = lowered.get("auto-submitted", "")
    if submitted and submitted.split(";")[0].strip() != _AUTO_SUBMITTED_MANUAL:
        return True
    if lowered.get("precedence", "") in _BULK_PRECEDENCE:
        return True
    # Собственная метка: письмо вернулось к нам через чужой автоответчик.
    if "x-loop" in lowered:
        return True
    return "list-id" in lowered or "list-unsubscribe" in lowered


def sender_address(header: str | None) -> str | None:
    """Извлечь адрес отправителя.

    ``From`` может содержать имя, кавычки и комментарии; сравнивать заголовок
    целиком нельзя.
    """
    if not header:
        return None
    _, address = parseaddr(header)
    address = address.strip().lower()
    return address if "@" in address else None


def recipients(*headers: str | None) -> list[str]:
    """Собрать адреса получателей из ``To`` и ``Cc``."""
    joined = ", ".join(header for header in headers if header)
    return [address.lower() for _, address in getaddresses([joined]) if "@" in address]


def authentication_passed(header: str | None) -> bool | None:
    """Прочитать вердикт проверки подлинности отправителя.

    Заголовок ``Authentication-Results`` проставляет принимающий почтовый
    сервер: SPF и DKIM проверяет он, у него для этого есть и адрес источника, и
    время. ``None`` означает, что заголовка нет — то есть перед ящиком нет MTA,
    который бы это делал.
    """
    if not header:
        return None
    lowered = header.lower()
    if "dkim=pass" in lowered or "spf=pass" in lowered:
        return True
    return not ("dkim=fail" in lowered or "spf=fail" in lowered or "dmarc=fail" in lowered)


def normalize_subject(subject: str | None) -> str:
    """Убрать префиксы ответа и пересылки из темы.

    Тема нужна только как заголовок новой заявки: связывать по ней ответы
    нельзя, но показывать «Re: Re: Fwd: Не работает почта» тоже незачем.
    """
    text = (subject or "").strip()
    while True:
        stripped = _SUBJECT_PREFIX.sub("", text)
        if stripped == text:
            return text.strip()
        text = stripped


def strip_quoted(body: str) -> str:
    """Отрезать цитату, подпись и служебный хвост письма.

    Порядок проверок важен: сначала наш разделитель — он однозначен, — и лишь
    затем эвристики по признакам почтовых клиентов, которые ошибаются.
    """
    text = body.replace("\r\n", "\n")

    marker = text.find(REPLY_MARKER)
    if marker != -1:
        return text[:marker].strip()

    lines = text.split("\n")
    cut = len(lines)
    for index, line in enumerate(lines):
        if _SIGNATURE.match(line) or any(pattern.match(line) for pattern in _QUOTE_HEADERS):
            cut = index
            break

    kept = lines[:cut]
    # Хвост из цитируемых строк убирается отдельно: клиент мог не поставить
    # никакого заголовка перед ними.
    while kept and (not kept[-1].strip() or kept[-1].lstrip().startswith(">")):
        kept.pop()
    return "\n".join(kept).strip()
