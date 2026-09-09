"""Проверки конфигурации: SEC-03, SEC-04, ARCH-03."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.core.config import Settings
from tests.conftest import VALID_DB_URL, VALID_SECRET


def _settings(env: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> Settings:
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    # _env_file=None: тест не должен зависеть от .env разработчика.
    return Settings(_env_file=None)


def test_secret_is_required(clean_env: pytest.MonkeyPatch) -> None:
    """Без JWT_SECRET настройки не собираются — приложение не стартует (SEC-03)."""
    with pytest.raises(ValidationError) as exc:
        _settings({"DATABASE_URL": VALID_DB_URL}, clean_env)
    assert any(error["loc"] == ("JWT_SECRET",) for error in exc.value.errors())


def test_database_url_is_required(clean_env: pytest.MonkeyPatch) -> None:
    """Без DATABASE_URL настройки не собираются."""
    with pytest.raises(ValidationError) as exc:
        _settings({"JWT_SECRET": VALID_SECRET}, clean_env)
    assert any(error["loc"] == ("DATABASE_URL",) for error in exc.value.errors())


@pytest.mark.parametrize("secret", ["change_me", "changeme", "secret", "test", "0123456789abcdef"])
def test_placeholder_and_short_secrets_rejected(secret: str, clean_env: pytest.MonkeyPatch) -> None:
    """Значение по умолчанию `change_me` и короткие ключи недопустимы (SEC-03)."""
    with pytest.raises(ValidationError):
        _settings({"DATABASE_URL": VALID_DB_URL, "JWT_SECRET": secret}, clean_env)


def test_cors_wildcard_rejected(clean_env: pytest.MonkeyPatch) -> None:
    """`*` не является URL, поэтому не может попасть в список origin'ов (SEC-04)."""
    with pytest.raises(ValidationError):
        _settings(
            {"DATABASE_URL": VALID_DB_URL, "JWT_SECRET": VALID_SECRET, "CORS_ALLOW_ORIGINS": "*"},
            clean_env,
        )


@pytest.mark.parametrize(
    "raw",
    ["http://localhost:3000, https://hd.test/", '["http://localhost:3000","https://hd.test"]'],
)
def test_cors_parsed_from_csv_and_json(raw: str, clean_env: pytest.MonkeyPatch) -> None:
    """Список origin'ов задаётся и через запятую, и в форме JSON."""
    settings = _settings(
        {"DATABASE_URL": VALID_DB_URL, "JWT_SECRET": VALID_SECRET, "CORS_ALLOW_ORIGINS": raw},
        clean_env,
    )
    assert settings.cors_origins == ["http://localhost:3000", "https://hd.test"]


def test_production_requires_cors(clean_env: pytest.MonkeyPatch) -> None:
    """В production пустой список origin'ов означает неработающий фронтенд."""
    with pytest.raises(ValidationError, match="CORS_ALLOW_ORIGINS"):
        _settings(
            {
                "DATABASE_URL": VALID_DB_URL,
                "JWT_SECRET": VALID_SECRET,
                "ENVIRONMENT": "production",
            },
            clean_env,
        )


def test_production_forbids_debug(clean_env: pytest.MonkeyPatch) -> None:
    """DEBUG в production раскрывает детали ошибок наружу."""
    with pytest.raises(ValidationError, match="DEBUG"):
        _settings(
            {
                "DATABASE_URL": VALID_DB_URL,
                "JWT_SECRET": VALID_SECRET,
                "ENVIRONMENT": "production",
                "DEBUG": "true",
                "CORS_ALLOW_ORIGINS": "https://hd.example.com",
            },
            clean_env,
        )


def test_unknown_variable_rejected(clean_env: pytest.MonkeyPatch) -> None:
    """`extra="forbid"` ловит опечатки в именах переменных окружения."""
    clean_env.setenv("DATABASE_URL", VALID_DB_URL)
    clean_env.setenv("JWT_SECRET", VALID_SECRET)
    clean_env.setenv("HELPDESK_TYPO", "1")
    with pytest.raises(ValidationError):
        Settings(_env_file=None, HELPDESK_TYPO="1")  # type: ignore[call-arg]


def test_secret_not_exposed_in_repr(clean_env: pytest.MonkeyPatch) -> None:
    """SecretStr не должен попадать в логи и трассировки."""
    settings = _settings({"DATABASE_URL": VALID_DB_URL, "JWT_SECRET": VALID_SECRET}, clean_env)
    assert VALID_SECRET not in repr(settings)


def test_compose_only_variable_accepted(clean_env: pytest.MonkeyPatch) -> None:
    """`.env`, собранный по .env.example, не должен ронять приложение.

    POSTGRES_PASSWORD нужен только docker compose, но лежит в том же .env, что
    читает pydantic-settings. При `extra="forbid"` необъявленное поле означало
    отказ запуска у любого, кто выполнил инструкцию из README.
    """
    settings = _settings(
        {
            "DATABASE_URL": VALID_DB_URL,
            "JWT_SECRET": VALID_SECRET,
            "POSTGRES_PASSWORD": "пароль-от-базы",
        },
        clean_env,
    )
    assert settings.POSTGRES_PASSWORD is not None
    # Значение остаётся секретом: в вывод и логи оно не попадает.
    assert "пароль-от-базы" not in repr(settings)
