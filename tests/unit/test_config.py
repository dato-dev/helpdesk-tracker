"""Проверки конфигурации: SEC-03, SEC-04, ARCH-03."""

from __future__ import annotations

import re
from pathlib import Path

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


# --- Необязательные секреты (M13) --------------------------------------------- #


@pytest.mark.parametrize(
    "name",
    ["IMAP_PASSWORD", "ALERTMANAGER_TOKEN", "TELEGRAM_BOT_TOKEN", "MATTERMOST_COMMAND_TOKEN"],
)
def test_empty_optional_secret_is_unset(clean_env: pytest.MonkeyPatch, name: str) -> None:
    """Пустое значение в ``.env`` означает «не настроено».

    Без этого получился бы ``SecretStr("")`` — «настроено» с точки зрения кода:
    воркер поднял бы цикл опроса Telegram с заведомо нерабочим токеном, а
    приёмник алертов объявил бы себя включённым.
    """
    settings = _settings(
        {"DATABASE_URL": VALID_DB_URL, "JWT_SECRET": VALID_SECRET, name: ""}, clean_env
    )
    assert getattr(settings, name) is None


def test_blank_bot_token_keeps_telegram_disabled(clean_env: pytest.MonkeyPatch) -> None:
    """Пробелы вместо токена бота канал не включают."""
    settings = _settings(
        {"DATABASE_URL": VALID_DB_URL, "JWT_SECRET": VALID_SECRET, "TELEGRAM_BOT_TOKEN": "   "},
        clean_env,
    )
    assert settings.telegram_enabled is False


def test_proxy_credentials_are_not_printed(clean_env: pytest.MonkeyPatch) -> None:
    """Пароль прокси не виден в представлении настроек.

    Учётные данные прокси стоят прямо в адресе, а настройки попадают и в
    трассировку, и в отладочный вывод.
    """
    proxy = "http://login:s3cret-pass@proxy.example.com:50100"
    settings = _settings(
        {"DATABASE_URL": VALID_DB_URL, "JWT_SECRET": VALID_SECRET, "TELEGRAM_PROXY_URL": proxy},
        clean_env,
    )

    assert "s3cret-pass" not in repr(settings)
    assert settings.TELEGRAM_PROXY_URL is not None
    assert settings.TELEGRAM_PROXY_URL.get_secret_value() == proxy


def test_env_example_documents_every_setting() -> None:
    """Каждое поле `Settings` описано в `.env.example`.

    Файл — единственный список настроек, который читает разворачивающий: ни в
    ConfigMap, ни в compose полного перечня нет. Настройка, добавленная в
    модель и забытая здесь, существует только для того, кто читал исходный код,
    — так потерялись `AUTOMATION_*`, появившиеся в M15.
    """
    text = Path(".env.example").read_text(encoding="utf-8")
    documented = set(re.findall(r"^([A-Z][A-Z0-9_]*)=", text, re.M))
    missing = sorted(set(Settings.model_fields) - documented)

    assert missing == [], f"не описаны в .env.example: {missing}"
