"""Хэширование паролей и работа с JWT.

Заменяет связку ``python-jose`` + ``passlib`` (SEC-05):

* ``python-jose`` 3.3.0 — CVE-2024-33663 (подмена алгоритма) и CVE-2024-33664
  (отказ в обслуживании при разборе JWE), проект малоактивен;
* ``passlib`` 1.7.4 — последний релиз в 2020 году, несовместим с Python 3.13+
  (удалён модуль ``crypt`` из стандартной библиотеки).

Модель токенов (M2, SEC-07): короткоживущий access и долгоживущий refresh с
ротацией. Оба несут ``jti`` (для отзыва) и ``sid`` — идентификатор сессии,
неизменный при ротации. Состояние сессий и отзывов хранится в Valkey, см.
``app.services.auth``.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, Final, Literal

import jwt
from pwdlib import PasswordHash
from pwdlib.exceptions import PwdlibError
from pwdlib.hashers.argon2 import Argon2Hasher

from app.core.config import settings

TokenType = Literal["access", "refresh"]

# Argon2id — победитель Password Hashing Competition и рекомендация OWASP.
# Параметры соответствуют профилю OWASP «19 MiB, t=2, p=1».
_password_hash: Final = PasswordHash(
    (
        Argon2Hasher(
            memory_cost=19 * 1024,
            time_cost=2,
            parallelism=1,
        ),
    )
)

# Проверяются при декодировании; отсутствие любого из них делает токен невалидным.
_REQUIRED_CLAIMS: Final[list[str]] = [
    "sub",
    "exp",
    "iat",
    "iss",
    "aud",
    "jti",
    "typ",
    "sid",
]


class TokenError(Exception):
    """Токен отсутствует, повреждён, просрочен или выпущен не для этого сервиса."""


def hash_password(password: str) -> str:
    """Захэшировать пароль для хранения в базе."""
    return _password_hash.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    """Проверить пароль против сохранённого хэша.

    Возвращает ``False`` и на неверном пароле, и на нечитаемом хэше: вызывающий
    код не должен различать эти случаи, чтобы не давать оракул на формат
    хранения.
    """
    verified, _ = verify_and_update_password(password, password_hash)
    return verified


def verify_and_update_password(password: str, password_hash: str) -> tuple[bool, str | None]:
    """Проверить пароль и вернуть обновлённый хэш, если параметры устарели.

    Второй элемент кортежа — новый хэш либо ``None``, если пересчёт не нужен.
    Позволяет прозрачно перехэшировать пароль при следующем успешном входе,
    когда параметры Argon2 ужесточаются.
    """
    try:
        return _password_hash.verify_and_update(password, password_hash)
    except (PwdlibError, ValueError, TypeError):
        # Нераспознанный или повреждённый хэш — вход невозможен. Сюда же
        # попадают унаследованные хэши passlib (``$bcrypt-sha256$``): они не
        # поддерживаются, пароли таких учётных записей подлежат сбросу через
        # `helpdesk set-password` (см. app/cli.py).
        return False, None


def _encode(
    subject: str | uuid.UUID,
    token_type: TokenType,
    session_id: str,
    lifetime: timedelta,
) -> str:
    """Собрать и подписать токен."""
    now = datetime.now(UTC)
    payload: dict[str, Any] = {
        "sub": str(subject),
        "typ": token_type,
        "sid": session_id,
        "iss": settings.JWT_ISSUER,
        "aud": settings.JWT_AUDIENCE,
        "iat": now,
        "nbf": now,
        "exp": now + lifetime,
        "jti": str(uuid.uuid4()),
    }
    return jwt.encode(payload, settings.JWT_SECRET.get_secret_value(), algorithm=settings.JWT_ALG)


def new_session_id() -> str:
    """Создать идентификатор сессии.

    Сессия объединяет цепочку refresh-токенов, полученных ротацией друг из
    друга: отзыв сессии закрывает всю цепочку разом.
    """
    return str(uuid.uuid4())


def create_access_token(
    subject: str | uuid.UUID,
    session_id: str,
    ttl: timedelta | None = None,
) -> str:
    """Выпустить access-токен для указанного пользователя."""
    return _encode(
        subject,
        "access",
        session_id,
        ttl or timedelta(minutes=settings.ACCESS_TOKEN_TTL_MINUTES),
    )


def create_refresh_token(
    subject: str | uuid.UUID,
    session_id: str,
    ttl: timedelta | None = None,
) -> str:
    """Выпустить refresh-токен для указанной сессии."""
    return _encode(
        subject,
        "refresh",
        session_id,
        ttl or timedelta(days=settings.REFRESH_TOKEN_TTL_DAYS),
    )


def decode_token(token: str, expected_type: TokenType = "access") -> dict[str, Any]:
    """Проверить подпись и claim'ы токена, вернуть его содержимое.

    Алгоритм задаётся явным списком: приём алгоритма из заголовка токена — это
    подмена алгоритма, в том числе понижение до ``none``.
    """
    try:
        payload: dict[str, Any] = jwt.decode(
            token,
            settings.JWT_SECRET.get_secret_value(),
            algorithms=[settings.JWT_ALG],
            issuer=settings.JWT_ISSUER,
            audience=settings.JWT_AUDIENCE,
            options={"require": _REQUIRED_CLAIMS, "verify_signature": True},
        )
    except jwt.PyJWTError as exc:
        raise TokenError(str(exc)) from exc

    if payload.get("typ") != expected_type:
        raise TokenError(f"Ожидался токен типа {expected_type!r}, получен {payload.get('typ')!r}")

    return payload
