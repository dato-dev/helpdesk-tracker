"""Контекст текущего запроса.

Идентификатор запроса нужен в местах, до которых не дотянуться параметром:
в логе внутри репозитория, в обработчике ошибок, в фоновой задаче. Передавать
его через всю цепочку вызовов означало бы протащить HTTP-деталь в доменный
слой, поэтому используется contextvars — они корректно работают с asyncio,
изолируя значение по задаче.
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterator

# Пустая строка, а не None: значение попадает в лог как есть, и отсутствие
# идентификатора не должно превращаться в строку "None".
_request_id: ContextVar[str] = ContextVar("request_id", default="")
_user_id: ContextVar[str] = ContextVar("user_id", default="")


def set_request_id(value: str) -> None:
    """Запомнить идентификатор текущего запроса."""
    _request_id.set(value)


def get_request_id() -> str:
    """Вернуть идентификатор текущего запроса или пустую строку."""
    return _request_id.get()


def set_user_id(value: str) -> None:
    """Запомнить пользователя, от имени которого идёт запрос.

    Заполняется после проверки токена: до неё личность неизвестна.
    """
    _user_id.set(value)


def get_user_id() -> str:
    """Вернуть идентификатор пользователя или пустую строку."""
    return _user_id.get()


@contextmanager
def request_context(request_id: str) -> Iterator[None]:
    """Установить контекст запроса и гарантированно снять его на выходе.

    Под uvicorn каждый запрос обрабатывается отдельной задачей asyncio, и та
    получает собственную копию контекста — значения не пересекались бы и без
    сброса. Но полагаться на это нельзя: стоит выполнить приложение в общей
    задаче (так работает ASGITransport в тестах), и ``user_id`` предыдущего
    запроса окажется в журнале следующего, ещё не прошедшего аутентификацию.
    """
    request_token = _request_id.set(request_id)
    user_token = _user_id.set("")
    try:
        yield
    finally:
        _user_id.reset(user_token)
        _request_id.reset(request_token)
