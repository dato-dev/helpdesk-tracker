"""Конфигурация приложения.

Все значения приходят из переменных окружения. Секреты не имеют безопасных
значений по умолчанию: приложение обязано падать на старте, а не работать с
предсказуемым ключом подписи (SEC-03).
"""

from __future__ import annotations

import json
from functools import lru_cache
from typing import Annotated, Literal

from pydantic import (
    AnyHttpUrl,
    BeforeValidator,
    Field,
    PostgresDsn,
    RedisDsn,
    SecretStr,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

Environment = Literal["local", "ci", "staging", "production"]

# RFC 7518 §3.2: ключ HMAC не должен быть короче длины хэша.
_MIN_SECRET_BYTES = 32

# Значения, встречавшиеся как заглушки и попадавшие в рантайм.
_FORBIDDEN_SECRETS = frozenset({"change_me", "changeme", "secret", "supersecret", "test"})


def _split_csv(value: object) -> object:
    """Развернуть список, записанный в переменной окружения через запятую.

    Переменные окружения — плоские строки, поэтому список origin'ов приходит как
    ``http://a,http://b``. JSON-форма (``["http://a"]``) тоже поддерживается: без
    маркера ``NoDecode`` pydantic-settings пытается разобрать значение как JSON
    раньше валидаторов поля и падает на обычной строке, поэтому разбор обеих
    форм выполняется здесь.
    """
    if not isinstance(value, str):
        return value
    text = value.strip()
    if text.startswith("["):
        return json.loads(text)
    return [item.strip() for item in text.split(",") if item.strip()]


CommaSeparated = Annotated[list[AnyHttpUrl], NoDecode, BeforeValidator(_split_csv)]


class Settings(BaseSettings):
    """Настройки приложения, собранные из окружения."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="forbid",
        case_sensitive=True,
        validate_default=True,
    )

    ENVIRONMENT: Environment = "local"
    DEBUG: bool = False

    # Переменная нужна docker compose: из неё собирается DATABASE_URL для
    # контейнеров и инициализируется сам PostgreSQL. Приложению она не нужна —
    # оно работает с готовым DATABASE_URL. Объявлена здесь только потому, что
    # `extra="forbid"` иначе роняет запуск на .env, собранном по .env.example.
    # Убирать forbid ради этого нельзя: он ловит опечатки в именах переменных.
    POSTGRES_PASSWORD: SecretStr | None = None

    # --- Хранилища ---------------------------------------------------------- #
    DATABASE_URL: PostgresDsn
    DATABASE_POOL_SIZE: int = Field(default=10, ge=1, le=100)
    DATABASE_POOL_MAX_OVERFLOW: int = Field(default=5, ge=0, le=100)
    DATABASE_ECHO: bool = False

    VALKEY_URL: RedisDsn = Field(default=RedisDsn("redis://localhost:6379/0"))

    # --- Безопасность ------------------------------------------------------- #
    # Обязательное поле без значения по умолчанию (SEC-03).
    JWT_SECRET: SecretStr
    JWT_ALG: Literal["HS256", "HS384", "HS512"] = "HS256"
    JWT_ISSUER: str = "helpdesk-tracker"
    JWT_AUDIENCE: str = "helpdesk-api"
    ACCESS_TOKEN_TTL_MINUTES: int = Field(default=15, ge=1, le=1440)
    REFRESH_TOKEN_TTL_DAYS: int = Field(default=14, ge=1, le=90)

    # --- Защита входа (SEC-06) ---------------------------------------------- #
    # Скользящее окно: не более N попыток входа за окно, отдельно по IP и по
    # адресу учётной записи.
    LOGIN_RATE_LIMIT_ATTEMPTS: int = Field(default=10, ge=1, le=1000)
    LOGIN_RATE_LIMIT_WINDOW_SECONDS: int = Field(default=300, ge=10, le=3600)

    # Учётная запись блокируется после серии неудачных попыток независимо от
    # того, с каких адресов они шли.
    LOGIN_LOCKOUT_THRESHOLD: int = Field(default=5, ge=1, le=100)
    LOGIN_LOCKOUT_SECONDS: int = Field(default=900, ge=30, le=86400)

    # --- Парольная политика (SEC-08) ---------------------------------------- #
    PASSWORD_MIN_LENGTH: int = Field(default=12, ge=8, le=128)

    # --- Сессия в браузере (SEC-09) ----------------------------------------- #
    # Refresh-токен уезжает в httpOnly-cookie: скрипт на странице его не
    # прочитает, поэтому XSS перестаёт означать бессрочный захват сессии.
    REFRESH_COOKIE_NAME: str = "helpdesk_refresh"
    # Отключается только для локальной разработки по http: браузер не примет
    # Secure-cookie с незащищённого origin'а. В production проверяется ниже.
    REFRESH_COOKIE_SECURE: bool = True
    REFRESH_COOKIE_SAMESITE: Literal["lax", "strict", "none"] = "lax"

    # --- Живое обновление (SSE) --------------------------------------------- #
    # Прокси и балансировщики рвут простаивающее соединение; комментарий в
    # потоке возвращает таймер обратного отсчёта в исходное состояние.
    SSE_KEEPALIVE_SECONDS: int = Field(default=25, ge=5, le=300)

    # Явный список origin'ов. Wildcard недопустим: он несовместим с
    # allow_credentials и открывает API любому источнику (SEC-04).
    CORS_ALLOW_ORIGINS: CommaSeparated = Field(default_factory=list)

    # --- Наблюдаемость ------------------------------------------------------ #
    LOG_LEVEL: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    # JSON нужен сборщику логов; при локальной разработке читаемее обычный текст.
    LOG_JSON: bool = True

    # Имя, под которым сервис виден в трассах, метриках и логах. Одно на все
    # три подсистемы: иначе связать их в интерфейсе наблюдаемости нельзя.
    SERVICE_NAME: str = "helpdesk-tracker"

    METRICS_ENABLED: bool = True
    # Адрес /metrics закрывать аутентификацией нельзя — Prometheus её не умеет;
    # доступ ограничивается на уровне сети (NetworkPolicy в M9).
    METRICS_PATH: str = "/metrics"

    # Пустой адрес выключает экспорт трасс: локально коллектора обычно нет, и
    # приложение не должно ни падать, ни ждать таймаута на каждый запрос.
    OTEL_EXPORTER_OTLP_ENDPOINT: str = ""
    # Доля трассируемых запросов. Полная запись на нагруженном стенде даёт
    # объём, который некуда девать; 1.0 оправдана только в разработке.
    OTEL_TRACES_SAMPLER_RATIO: float = Field(default=1.0, ge=0.0, le=1.0)

    @field_validator("JWT_SECRET")
    @classmethod
    def _check_secret_strength(cls, value: SecretStr) -> SecretStr:
        """Отклонить слишком короткий или заведомо небезопасный секрет.

        RFC 7518 §3.2 требует для HMAC-SHA256 ключ не короче длины хэша, то
        есть 32 байт. Отдельно отсекаются значения-заглушки, попадавшие в
        рантайм из значения по умолчанию (SEC-03).
        """
        secret = value.get_secret_value()
        if len(secret.encode()) < _MIN_SECRET_BYTES:
            raise ValueError(
                f"JWT_SECRET короче {_MIN_SECRET_BYTES} байт. "
                f"Сгенерируйте ключ: python -c 'import secrets; print(secrets.token_urlsafe(48))'"
            )
        if secret.lower() in _FORBIDDEN_SECRETS:
            raise ValueError("JWT_SECRET содержит значение-заглушку и не может использоваться")
        return value

    @model_validator(mode="after")
    def _check_production_invariants(self) -> Settings:
        """Проверить требования, обязательные только в боевом окружении."""
        if self.ENVIRONMENT == "production":
            if self.DEBUG:
                raise ValueError("DEBUG недопустим при ENVIRONMENT=production")
            if not self.CORS_ALLOW_ORIGINS:
                raise ValueError("CORS_ALLOW_ORIGINS обязателен при ENVIRONMENT=production")
            if not self.REFRESH_COOKIE_SECURE:
                raise ValueError("REFRESH_COOKIE_SECURE обязателен при ENVIRONMENT=production")
        return self

    @property
    def is_production(self) -> bool:
        """Признак боевого окружения."""
        return self.ENVIRONMENT == "production"

    @property
    def cors_origins(self) -> list[str]:
        """Origin'ы в виде строк для CORSMiddleware."""
        return [str(origin).rstrip("/") for origin in self.CORS_ALLOW_ORIGINS]

    @property
    def database_url_sync(self) -> str:
        """URL подключения для синхронного драйвера.

        Используется Alembic: миграции выполняются синхронно.
        """
        return str(self.DATABASE_URL)

    @property
    def database_url_async(self) -> str:
        """URL подключения для асинхронного драйвера.

        psycopg3 поддерживает оба режима одним драйвером, поэтому строка
        подключения совпадает. Отдельное свойство существует, чтобы место
        подстановки было явным, если драйвер когда-нибудь разойдётся.
        """
        return str(self.DATABASE_URL)


@lru_cache
def get_settings() -> Settings:
    """Вернуть настройки приложения.

    Кэшируется, чтобы окружение читалось и валидировалось один раз за процесс.
    В тестах кэш сбрасывается через ``get_settings.cache_clear()``.
    """
    return Settings()


settings = get_settings()
