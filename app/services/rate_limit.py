"""Ограничение частоты входа и блокировка учётных записей (SEC-06).

Две независимые защиты:

Скользящее окно
    Ограничивает частоту попыток с одного адреса и по одному email. Реализовано
    отсортированным множеством: элементы — отметки времени попыток, устаревшие
    удаляются перед подсчётом. В отличие от фиксированного окна не допускает
    двойной нормы на стыке двух интервалов.

Блокировка учётной записи
    Считает подряд идущие неудачные попытки по конкретному пользователю
    независимо от того, с каких адресов они шли. Успешный вход обнуляет счётчик.

Обе защиты нужны вместе: окно по IP не мешает распределённому перебору одного
пароля с множества адресов, а блокировка учётной записи без окна по IP
позволяет перебирать чужие адреса, вызывая отказ в обслуживании их владельцам.
"""

from __future__ import annotations

import time
import uuid
from typing import TYPE_CHECKING, cast

from app.core.config import settings

if TYPE_CHECKING:
    from valkey.asyncio import Valkey

_WINDOW_KEY = "rl:login:{scope}:{value}"
_FAILURES_KEY = "login-failures:{user_id}"
_LOCKOUT_KEY = "lockout:{user_id}"


async def _hit_window(valkey: Valkey, key: str, limit: int, window_seconds: int) -> bool:
    """Учесть попытку и сообщить, уложилась ли она в лимит.

    Операции идут одним конвейером, чтобы между очисткой и подсчётом не
    вклинилась параллельная попытка.
    """
    now = time.time()
    pipe = valkey.pipeline()
    pipe.zremrangebyscore(key, 0, now - window_seconds)
    pipe.zadd(key, {str(uuid.uuid4()): now})
    pipe.zcard(key)
    pipe.expire(key, window_seconds)
    # Pipeline.execute в valkey-py не аннотирован; результат — список
    # ответов на команды конвейера в порядке их добавления.
    count = cast("int", (await pipe.execute())[2])
    return count <= limit


async def allow(valkey: Valkey, scope: str, value: str, limit: int, window_seconds: int) -> bool:
    """Общее скользящее окно для произвольного действия.

    Нужно там, где ограничить надо не вход, а действие, создающее состояние на
    сервере: начало входа через провайдера кладёт в Valkey запись со сроком
    жизни в минуты, и без ограничения поток запросов заполняет память.
    """
    key = _WINDOW_KEY.format(scope=scope, value=value)
    return await _hit_window(valkey, key, limit, window_seconds)


async def check_login_allowed(valkey: Valkey, client_ip: str, email: str) -> bool:
    """Проверить, разрешена ли попытка входа с этого адреса и для этого email.

    Оба счётчика увеличиваются всегда — иначе исчерпавший лимит клиент мог бы
    удерживать его на грани, чередуя запросы.
    """
    limit = settings.LOGIN_RATE_LIMIT_ATTEMPTS
    window = settings.LOGIN_RATE_LIMIT_WINDOW_SECONDS
    ip_ok = await _hit_window(
        valkey, _WINDOW_KEY.format(scope="ip", value=client_ip), limit, window
    )
    # Адрес приводится к нижнему регистру: иначе лимит обходится сменой
    # регистра, а пользователь при этом находится тем же запросом к базе.
    email_ok = await _hit_window(
        valkey, _WINDOW_KEY.format(scope="email", value=email.lower()), limit, window
    )
    return ip_ok and email_ok


async def is_locked_out(valkey: Valkey, user_id: object) -> bool:
    """Проверить, заблокирована ли учётная запись после неудачных попыток."""
    return cast("int", await valkey.exists(_LOCKOUT_KEY.format(user_id=user_id))) > 0


async def register_failure(valkey: Valkey, user_id: object) -> None:
    """Учесть неудачную попытку входа и при необходимости заблокировать вход."""
    key = _FAILURES_KEY.format(user_id=user_id)
    pipe = valkey.pipeline()
    pipe.incr(key)
    pipe.expire(key, settings.LOGIN_LOCKOUT_SECONDS)
    failures = cast("int", (await pipe.execute())[0])

    if failures >= settings.LOGIN_LOCKOUT_THRESHOLD:
        await valkey.set(
            _LOCKOUT_KEY.format(user_id=user_id), "1", ex=settings.LOGIN_LOCKOUT_SECONDS
        )
        await valkey.delete(key)


async def reset_failures(valkey: Valkey, user_id: object) -> None:
    """Сбросить счётчик после успешного входа."""
    await valkey.delete(_FAILURES_KEY.format(user_id=user_id))
