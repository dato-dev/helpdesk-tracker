"""Проверки хэширования и токенов: SEC-05."""

from __future__ import annotations

import uuid
from datetime import timedelta

import jwt
import pytest

from app.core.security import (
    TokenError,
    create_access_token,
    create_refresh_token,
    decode_token,
    hash_password,
    new_session_id,
    verify_and_update_password,
    verify_password,
)

PASSWORD = "correct horse battery staple"


def test_hash_uses_argon2id() -> None:
    """Пароли хранятся в Argon2id, а не в устаревшем bcrypt из passlib."""
    assert hash_password(PASSWORD).startswith("$argon2id$")


def test_salt_makes_hashes_unique() -> None:
    """Одинаковые пароли дают разные хэши."""
    assert hash_password(PASSWORD) != hash_password(PASSWORD)


def test_correct_password_accepted() -> None:
    assert verify_password(PASSWORD, hash_password(PASSWORD))


def test_wrong_password_rejected() -> None:
    assert not verify_password("wrong", hash_password(PASSWORD))


@pytest.mark.parametrize(
    "stored",
    [
        "",
        "не-хэш",
        # Формат passlib, оставшийся от прежней реализации: должен приводить к
        # отказу во входе, а не к исключению в обработчике (SEC-05).
        "$bcrypt-sha256$v=2,t=2b,r=12$abcdefghijklmnopqrstuv$wxyz",
    ],
)
def test_unreadable_hash_does_not_raise(stored: str) -> None:
    """Повреждённый или унаследованный хэш даёт False, а не исключение."""
    assert verify_password(PASSWORD, stored) is False


def test_current_hash_needs_no_update() -> None:
    verified, updated = verify_and_update_password(PASSWORD, hash_password(PASSWORD))
    assert verified
    assert updated is None


def test_token_contains_required_claims() -> None:
    """Без jti и sid невозможны ни отзыв токена, ни закрытие сессии (SEC-07)."""
    subject = uuid.uuid4()
    session_id = new_session_id()
    payload = decode_token(create_access_token(subject, session_id))
    assert payload["sub"] == str(subject)
    assert payload["typ"] == "access"
    assert payload["sid"] == session_id
    assert {"jti", "iat", "exp", "iss", "aud"} <= payload.keys()


def test_refresh_token_has_own_type() -> None:
    """Типы токенов различимы: refresh не подойдёт как access и наоборот."""
    session_id = new_session_id()
    payload = decode_token(create_refresh_token(uuid.uuid4(), session_id), "refresh")
    assert payload["typ"] == "refresh"
    assert payload["sid"] == session_id


def test_rotation_keeps_session_and_changes_jti() -> None:
    """Ротация сохраняет сессию, но выдаёт новый идентификатор токена."""
    subject, session_id = uuid.uuid4(), new_session_id()
    first = decode_token(create_refresh_token(subject, session_id), "refresh")
    second = decode_token(create_refresh_token(subject, session_id), "refresh")
    assert first["sid"] == second["sid"]
    assert first["jti"] != second["jti"]


def test_alg_none_rejected() -> None:
    """Подмена алгоритма — уязвимость, из-за которой заменён python-jose."""
    forged = jwt.encode({"sub": "x", "typ": "access", "sid": "s"}, key="", algorithm="none")
    with pytest.raises(TokenError):
        decode_token(forged)


def test_foreign_signature_rejected() -> None:
    forged = jwt.encode(
        {
            "sub": "x",
            "typ": "access",
            "iss": "helpdesk-tracker",
            "aud": "helpdesk-api",
            "iat": 0,
            "exp": 9_999_999_999,
            "jti": "1",
            "sid": "s",
        },
        "чужой ключ достаточной длины для подписи HS256",
        algorithm="HS256",
    )
    with pytest.raises(TokenError):
        decode_token(forged)


def test_expired_token_rejected() -> None:
    expired = create_access_token(uuid.uuid4(), new_session_id(), ttl=timedelta(seconds=-1))
    with pytest.raises(TokenError):
        decode_token(expired)


def test_token_type_is_checked() -> None:
    """Access-токен не должен приниматься там, где ожидается refresh (задел M2)."""
    with pytest.raises(TokenError):
        decode_token(create_access_token(uuid.uuid4(), new_session_id()), expected_type="refresh")


def test_malformed_token_rejected() -> None:
    with pytest.raises(TokenError):
        decode_token("не.токен.вовсе")
