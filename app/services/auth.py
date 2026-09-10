"""Управление сессиями и токенами (SEC-07).

Состояние хранится в Valkey:

``session:{sid}``
    Идентификатор refresh-токена (``jti``), действительного для этой сессии
    прямо сейчас. Ротация переписывает значение; выход удаляет ключ. TTL равен
    оставшемуся времени жизни refresh-токена, поэтому мусор не копится.

``denylist:{jti}``
    Отозванный access-токен. Существует до момента его естественного
    истечения — дольше держать бессмысленно, подпись всё равно перестанет
    приниматься.

Ротация с обнаружением повторного использования. Каждый refresh одноразовый:
после обмена его ``jti`` перестаёт быть текущим для сессии. Если предъявлен
refresh с устаревшим ``jti``, значит либо токен украли и им уже воспользовались,
либо украли следующий за ним. Отличить эти случаи нельзя, поэтому сессия
закрывается целиком (OWASP, Refresh Token Rotation).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, cast

from app.core.security import (
    TokenError,
    create_access_token,
    create_refresh_token,
    decode_token,
    new_session_id,
)

if TYPE_CHECKING:
    from valkey.asyncio import Valkey

# Клиент valkey-py использует общие аннотации для синхронной и асинхронной
# реализаций, поэтому статически возвращает `Awaitable[Any] | Any`. Отсюда
# явные cast ниже: у асинхронного клиента результат нужно дожидаться.

_SESSION_KEY = "session:{sid}"
_DENYLIST_KEY = "denylist:{jti}"


@dataclass(frozen=True, slots=True)
class TokenPair:
    """Пара токенов, выдаваемая при входе и при обновлении."""

    access_token: str
    refresh_token: str
    # Идентификатор сессии. Возвращается наружу, чтобы вызывающий мог привязать
    # к сессии внешние сведения — например, сессию у OIDC-провайдера, которую
    # предстоит закрыть при выходе (M11).
    session_id: str


def _ttl_seconds(payload: dict[str, object]) -> int:
    """Сколько секунд осталось жить токену.

    Не меньше единицы: Valkey отвергает ``EX`` со значением 0 и отрицательным,
    а уже просроченный токен всё равно не пройдёт проверку подписи.
    """
    exp = float(payload["exp"])  # type: ignore[arg-type]
    remaining = exp - datetime.now(UTC).timestamp()
    return max(1, math.ceil(remaining))


async def issue_pair(valkey: Valkey, user_id: object) -> TokenPair:
    """Открыть новую сессию и выдать пару токенов."""
    session_id = new_session_id()
    refresh = create_refresh_token(str(user_id), session_id)
    payload = decode_token(refresh, expected_type="refresh")
    await valkey.set(_SESSION_KEY.format(sid=session_id), payload["jti"], ex=_ttl_seconds(payload))
    return TokenPair(create_access_token(str(user_id), session_id), refresh, session_id)


async def rotate(valkey: Valkey, refresh_token: str) -> tuple[TokenPair, str]:
    """Обменять refresh-токен на новую пару. Вернуть пару и идентификатор владельца.

    Повторное использование уже обменянного токена закрывает сессию целиком.
    """
    payload = decode_token(refresh_token, expected_type="refresh")
    session_id = str(payload["sid"])
    key = _SESSION_KEY.format(sid=session_id)

    current_jti = cast("str | None", await valkey.get(key))
    if current_jti is None:
        raise TokenError("Сессия завершена или истекла")

    if current_jti != payload["jti"]:
        # Токен подлинный, но уже обменян: признак кражи. Закрываем сессию,
        # чтобы обесценить и тот экземпляр, который сейчас у злоумышленника.
        await valkey.delete(key)
        raise TokenError("Повторное использование refresh-токена, сессия закрыта")

    user_id = str(payload["sub"])
    new_refresh = create_refresh_token(user_id, session_id)
    new_payload = decode_token(new_refresh, expected_type="refresh")
    await valkey.set(key, new_payload["jti"], ex=_ttl_seconds(new_payload))
    return TokenPair(create_access_token(user_id, session_id), new_refresh, session_id), user_id


async def revoke_session(valkey: Valkey, access_payload: dict[str, object]) -> None:
    """Завершить сессию: закрыть её и отозвать предъявленный access-токен.

    Отзыв access-токена нужен отдельно: он самодостаточен и до истечения срока
    остался бы действительным даже после удаления сессии.
    """
    await valkey.delete(_SESSION_KEY.format(sid=str(access_payload["sid"])))
    await valkey.set(
        _DENYLIST_KEY.format(jti=str(access_payload["jti"])),
        "1",
        ex=_ttl_seconds(access_payload),
    )


async def is_revoked(valkey: Valkey, jti: str) -> bool:
    """Проверить, отозван ли access-токен с таким ``jti``."""
    return cast("int", await valkey.exists(_DENYLIST_KEY.format(jti=jti))) > 0


async def is_session_active(valkey: Valkey, session_id: str) -> bool:
    """Проверить, что сессия ещё открыта.

    Позволяет выходу из системы обесценить access-токены сессии, даже если
    конкретный ``jti`` в списке отозванных отсутствует.
    """
    return cast("int", await valkey.exists(_SESSION_KEY.format(sid=session_id))) > 0
