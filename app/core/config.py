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

from app.domain.assistant import LlmProvider
from app.domain.retry import RetryPolicy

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

    # --- Внешний адрес системы ---------------------------------------------- #
    # Ссылка на заявку в письме и в теле webhook. Собирать её из заголовка Host
    # нельзя: письмо отправляет воркер, у которого никакого запроса нет.
    PUBLIC_BASE_URL: AnyHttpUrl = Field(default=AnyHttpUrl("http://localhost:8001"))

    # --- Воркеры (M10) ------------------------------------------------------ #
    # Как часто воркер заглядывает в пустую очередь. Очередь опрашивается, а не
    # блокирует чтение: блокирующее ожидание занимает соединение Valkey на всё
    # время простоя, а выигрыш — доли секунды на уведомлении, которое всё равно
    # идёт по сети к SMTP-серверу.
    WORKER_POLL_INTERVAL_SECONDS: float = Field(default=1.0, ge=0.05, le=60.0)
    # Проход по просроченным срокам. Минута — компромисс: нормативы SLA
    # измеряются десятками минут, и более частая проверка ничего не уточняет.
    WORKER_SLA_INTERVAL_SECONDS: float = Field(default=60.0, ge=5.0, le=3600.0)
    # Обслуживание очереди: перенос отложенных в готовые и возврат зависших.
    WORKER_MAINTENANCE_INTERVAL_SECONDS: float = Field(default=15.0, ge=1.0, le=600.0)
    # Порт, на котором воркер отдаёт свои метрики. У него нет HTTP-API, но без
    # /metrics он остаётся слепым пятном: очередь растёт, и никто не знает.
    WORKER_METRICS_PORT: int = Field(default=9100, ge=1024, le=65535)

    # --- Повторные попытки доставки ----------------------------------------- #
    NOTIFY_MAX_ATTEMPTS: int = Field(default=6, ge=1, le=50)
    NOTIFY_RETRY_BASE_SECONDS: float = Field(default=10.0, ge=1.0, le=3600.0)
    NOTIFY_RETRY_FACTOR: float = Field(default=3.0, ge=1.0, le=10.0)
    NOTIFY_RETRY_MAX_SECONDS: float = Field(default=3600.0, ge=1.0, le=86400.0)
    NOTIFY_RETRY_JITTER: float = Field(default=0.2, ge=0.0, le=1.0)
    # Сколько уведомление вправе находиться в состоянии «отправляется». По
    # истечении оно считается брошенным: процесс, взявший его, умер. Должно
    # заметно превышать таймауты SMTP и HTTP, иначе живая отправка будет
    # продублирована.
    NOTIFY_CLAIM_TIMEOUT_SECONDS: int = Field(default=300, ge=30, le=3600)
    NOTIFY_BATCH_SIZE: int = Field(default=20, ge=1, le=500)

    # --- Почта -------------------------------------------------------------- #
    # Пустой хост выключает канал: уведомление помечается недоставляемым сразу,
    # а не копит шесть попыток к несуществующему серверу.
    SMTP_HOST: str = ""
    SMTP_PORT: int = Field(default=587, ge=1, le=65535)
    SMTP_USERNAME: str = ""
    SMTP_PASSWORD: SecretStr | None = None
    SMTP_STARTTLS: bool = True
    SMTP_TIMEOUT_SECONDS: float = Field(default=10.0, ge=1.0, le=120.0)
    SMTP_FROM: str = "helpdesk@example.com"
    SMTP_FROM_NAME: str = "Служба поддержки"

    # --- Внешняя аутентификация (M11) --------------------------------------- #
    # Сколько живёт незавершённая попытка входа: от перехода к провайдеру до
    # возврата с кодом. Десять минут — рекомендация OAuth 2.1 для `state`.
    # Больше означало бы более широкое окно для подстановки чужого кода.
    OIDC_STATE_TTL_SECONDS: int = Field(default=600, ge=60, le=3600)
    # Кэш ключей подписи и документа конфигурации провайдера. Ключи ротируются
    # редко; при неизвестном `kid` они перечитываются, не дожидаясь истечения.
    OIDC_JWKS_CACHE_SECONDS: int = Field(default=3600, ge=60, le=86400)
    OIDC_DISCOVERY_CACHE_SECONDS: int = Field(default=3600, ge=60, le=86400)
    OIDC_HTTP_TIMEOUT_SECONDS: float = Field(default=10.0, ge=1.0, le=60.0)
    # Допустимое расхождение часов с провайдером при проверке exp/iat.
    OIDC_CLOCK_SKEW_SECONDS: int = Field(default=60, ge=0, le=600)
    # Путь на фронтенде, куда провайдер возвращает пользователя с кодом. Полный
    # `redirect_uri` собирается с PUBLIC_BASE_URL и регистрируется у провайдера.
    OIDC_REDIRECT_PATH: str = "/auth/callback"
    # Разрешение на http:// в адресах провайдера. Нужно только для локального
    # стенда: по незащищённому каналу уходит код авторизации, обмен которого
    # даёт полный доступ к учётной записи.
    OIDC_ALLOW_INSECURE: bool = False

    # --- Приём заявок почтой (M13) ------------------------------------------ #
    # Пустой хост выключает канал целиком: воркер не станет опрашивать ящик,
    # которого нет.
    IMAP_HOST: str = ""
    IMAP_PORT: int = Field(default=993, ge=1, le=65535)
    IMAP_USERNAME: str = ""
    IMAP_PASSWORD: SecretStr | None = None
    IMAP_USE_SSL: bool = True
    IMAP_FOLDER: str = "INBOX"
    IMAP_TIMEOUT_SECONDS: float = Field(default=30.0, ge=1.0, le=300.0)
    # Опрос, а не IMAP IDLE: письмо в поддержку не требует секундной реакции, а
    # IDLE держит соединение открытым и требует отдельной обработки обрывов.
    INBOX_POLL_INTERVAL_SECONDS: float = Field(default=60.0, ge=5.0, le=3600.0)
    INBOX_BATCH_SIZE: int = Field(default=20, ge=1, le=200)
    # Заводить учётную запись отправителю, которого мы не знаем. В этом и смысл
    # приёма почты: заявитель пишет с корпоративного адреса, ничего не
    # регистрируя. Отключается там, где обращения принимают только от своих.
    INBOX_CREATE_UNKNOWN_SENDERS: bool = True
    # Принимать письма только с подтверждённым отправителем. Требует MTA перед
    # ящиком, который проставляет Authentication-Results: SPF и DKIM проверяет
    # он. Без такого MTA включать бессмысленно — заголовка просто не будет.
    INBOX_REQUIRE_AUTHENTICATED_SENDER: bool = False
    INBOX_DEFAULT_PRIORITY: str = "low"

    # --- Инциденты из Alertmanager (M13) ------------------------------------ #
    # Пустой токен выключает приёмник: открытый эндпоинт, заводящий заявки,
    # превратился бы в способ засорить очередь поддержки.
    ALERTMANAGER_TOKEN: SecretStr | None = None
    # Соответствие уровня алерта коду приоритета: «critical=high,warning=low».
    ALERT_SEVERITY_PRIORITIES: str = "critical=high,warning=high,info=low"
    ALERT_DEFAULT_PRIORITY: str = "low"
    # Учётная запись, от имени которой заводятся инциденты. Создаётся при первом
    # алерте и не имеет пароля: входить ею нельзя.
    ALERT_REQUESTER_EMAIL: str = "alertmanager@helpdesk.local"

    # --- Telegram (M13) ------------------------------------------------------ #
    TELEGRAM_BOT_TOKEN: SecretStr | None = None
    # Прокси для обращений к Bot API. В России домен api.telegram.org
    # недоступен, и без прокси бот не запустится. Поддерживаются http://,
    # https:// и socks5://. Тип — SecretStr, потому что учётные данные прокси
    # обычно стоят прямо в адресе: обычная строка попала бы в вывод настроек и
    # в трассировку как есть.
    TELEGRAM_PROXY_URL: SecretStr | None = None
    # Адрес Bot API. Меняется, когда организация поднимает собственный сервер
    # telegram-bot-api вместо обращения к облаку.
    TELEGRAM_API_URL: str = "https://api.telegram.org"
    # Длительность долгого опроса. Telegram держит запрос открытым, пока не появится
    # обновление; значение должно быть меньше таймаута прокси.
    TELEGRAM_POLL_TIMEOUT_SECONDS: int = Field(default=25, ge=1, le=60)

    # --- Векторный поиск и подсказки (M14) ------------------------------------ #
    # Адрес поставщика эмбеддингов, совместимого с OpenAI (`/v1/embeddings`).
    # Пустой выключает векторный поиск целиком: полнотекстовый продолжает
    # работать, и подсказки продолжают появляться.
    #
    # Годится и облачный поставщик, и локально поднятая Ollama или LocalAI —
    # тем самым выполняется требование «возможность работать полностью
    # локально», не таща в образ модель.
    EMBEDDING_BASE_URL: str = ""
    EMBEDDING_MODEL: str = "bge-m3"
    EMBEDDING_API_KEY: SecretStr | None = None
    # Размерность обязана совпадать с колонкой `vector(N)` в схеме. Расхождение
    # обнаруживается при первом же обращении и выключает векторный поиск, а не
    # пишет в базу мусор.
    EMBEDDING_DIMENSIONS: int = Field(default=1024, ge=64, le=4096)
    EMBEDDING_TIMEOUT_SECONDS: float = Field(default=30.0, ge=1.0, le=300.0)
    # Сколько текстов отправлять одним запросом и сколько записей обрабатывать
    # за проход воркера.
    EMBEDDING_BATCH_SIZE: int = Field(default=16, ge=1, le=128)
    EMBEDDING_POLL_INTERVAL_SECONDS: float = Field(default=30.0, ge=1.0, le=3600.0)
    # Отправлять ли текст во внешнюю модель без обезличивания. Выключено:
    # включать имеет смысл только для модели, поднятой в своём контуре.
    EMBEDDING_SKIP_REDACTION: bool = False

    # --- Автотриаж и дубликаты (M14) ------------------------------------------ #
    # Сколько закрытых заявок опрашивать при классификации. Пять — компромисс:
    # при трёх одна неверно размеченная заявка решает исход, при пятнадцати в
    # голосование попадают заявки, похожие только отдалённо.
    TRIAGE_NEIGHBOURS: int = Field(default=5, ge=3, le=50)
    # Порог уверенности, ниже которого решение принимает человек. 0.6 означает
    # «за победителя больше половины голосов с заметным перевесом».
    TRIAGE_CONFIDENCE_THRESHOLD: float = Field(default=0.6, ge=0.0, le=1.0)
    # Косинусное расстояние, дальше которого сосед не голосует. Поиск по k
    # ближайшим всегда возвращает k штук, как бы далеко они ни были: без порога
    # на пустеющем архиве голосовали бы случайные заявки.
    TRIAGE_MAX_DISTANCE: float = Field(default=0.45, ge=0.0, le=2.0)
    # Применять ли предложение автоматически. Выключение оставляет подсказку
    # сотруднику, но не трогает саму заявку.
    TRIAGE_AUTO_APPLY: bool = True
    # Насколько близкой обязана быть заявка, чтобы считаться возможным дублем.
    # Строже порога триажа: «похоже по теме» и «то же самое» — разные вещи.
    DUPLICATE_MAX_DISTANCE: float = Field(default=0.25, ge=0.0, le=2.0)
    DUPLICATE_LIMIT: int = Field(default=5, ge=1, le=20)

    # --- Правила автоматизации (M15) ------------------------------------------ #
    # Как часто искать заявки, подходящие под правила по времени, и сколько
    # проверять за проход. Минута — как у контроля сроков: правила по времени
    # измеряются десятками минут, и более частый проход ничего не уточняет.
    AUTOMATION_INTERVAL_SECONDS: float = Field(default=60.0, ge=5.0, le=3600.0)
    AUTOMATION_BATCH_SIZE: int = Field(default=200, ge=1, le=1000)

    # --- Генеративная помощь сотруднику (M14) --------------------------------- #
    # Поставщик генеративной модели: `anthropic` (Messages API) либо `openai`
    # (совместимый /v1/chat/completions — его понимают и Ollama, и LocalAI, и
    # vLLM). Пустой выключает черновики и сводки целиком; остальное работает.
    #
    # Отдельно от EMBEDDING_*: у генерации другая цена, другой объём
    # отправляемых данных и другое последствие отказа (см. ADR-0015).
    LLM_PROVIDER: Literal["", "anthropic", "openai"] = ""
    # Адрес поставщика. Для anthropic пустой означает облако Anthropic; для
    # openai обязателен — им и задаётся локальный контур:
    #   LLM_PROVIDER=openai
    #   LLM_BASE_URL=http://ollama:11434
    LLM_BASE_URL: str = ""
    LLM_API_KEY: SecretStr | None = None
    LLM_MODEL: str = "claude-sonnet-5"
    # Прокси для обращений к модели. В России домен api.anthropic.com
    # недоступен. Тип — SecretStr: учётные данные прокси обычно стоят прямо в
    # адресе, и обычная строка попала бы в вывод настроек и в трассировку.
    LLM_PROXY_URL: SecretStr | None = None
    # Предел длины ответа. Черновик ответа и сводка — это абзацы, а не
    # страницы; платят при этом за каждый токен.
    LLM_MAX_TOKENS: int = Field(default=1000, ge=64, le=8192)
    # Генерация идёт дольше эмбеддинга: ответ пишется по токену.
    LLM_TIMEOUT_SECONDS: float = Field(default=60.0, ge=1.0, le=300.0)
    # Отправлять ли текст без обезличивания. Имеет смысл только для модели,
    # поднятой в своём контуре.
    LLM_SKIP_REDACTION: bool = False
    # Сколько обращений к модели разрешено одному сотруднику в окне. Генерация
    # платная, и без ограничения одна зажатая кнопка стоит организации счёта.
    LLM_RATE_LIMIT: int = Field(default=20, ge=1, le=1000)
    LLM_RATE_WINDOW_SECONDS: int = Field(default=3600, ge=60, le=86_400)

    # --- Трекеры задач (M12) -------------------------------------------------- #
    # Учётная запись, от имени которой действия трекера попадают в журнал
    # заявки. Заводится сама при первом событии и пароля не имеет.
    TRACKER_ACTOR_EMAIL: str = "trackers@helpdesk.local"
    # Сколько операций забирать за один проход воркера и как часто ходить.
    TRACKER_POLL_INTERVAL_SECONDS: float = Field(default=2.0, ge=0.1, le=60.0)
    TRACKER_BATCH_SIZE: int = Field(default=10, ge=1, le=100)
    TRACKER_HTTP_TIMEOUT_SECONDS: float = Field(default=15.0, ge=1.0, le=120.0)

    # --- Mattermost (M13) ---------------------------------------------------- #
    # Токен slash-команды, который выдаёт Mattermost при её создании. Пустой
    # выключает приёмник.
    MATTERMOST_COMMAND_TOKEN: SecretStr | None = None

    # Срок жизни кода привязки чата к учётной записи. Код одноразовый; минуты
    # достаточно, чтобы перейти в мессенджер и отправить его боту.
    CHANNEL_LINK_CODE_TTL_SECONDS: int = Field(default=600, ge=60, le=3600)

    # --- Каталоги LDAP (M11) ------------------------------------------------ #
    # Разрешение подключаться к каталогу без проверки сертификата. Шифрование
    # при этом остаётся, но защищает только от пассивного перехвата: подменить
    # сервер, которому мы отдаём пароль пользователя, оно не мешает.
    LDAP_ALLOW_INSECURE: bool = False
    # Как часто фоновая синхронизация обходит каталоги. Состав групп меняется
    # редко, а полный обход тысячи записей — заметная нагрузка на контроллер.
    LDAP_SYNC_INTERVAL_SECONDS: float = Field(default=900.0, ge=60.0, le=86400.0)

    # --- Исходящие webhook -------------------------------------------------- #
    WEBHOOK_TIMEOUT_SECONDS: float = Field(default=10.0, ge=1.0, le=120.0)
    # Разрешение на http:// для получателей. Тело webhook содержит данные
    # заявки, а подпись HMAC защищает от подделки, но не от чтения.
    WEBHOOK_ALLOW_INSECURE: bool = False

    @field_validator(
        "IMAP_PASSWORD",
        "ALERTMANAGER_TOKEN",
        "TELEGRAM_BOT_TOKEN",
        "TELEGRAM_PROXY_URL",
        "MATTERMOST_COMMAND_TOKEN",
        "EMBEDDING_API_KEY",
        "LLM_API_KEY",
        "LLM_PROXY_URL",
        mode="before",
    )
    @classmethod
    def _empty_means_unset(cls, value: object) -> object:
        """Считать пустое значение отсутствующим.

        В ``.env`` необязательный секрет остаётся объявленным, но пустым:
        ``TELEGRAM_BOT_TOKEN=``. Без этой замены получилось бы ``SecretStr("")``
        — «настроено» с точки зрения кода, и воркер поднимал бы цикл опроса с
        заведомо нерабочим токеном.
        """
        if isinstance(value, str) and not value.strip():
            return None
        return value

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
            if self.WEBHOOK_ALLOW_INSECURE:
                raise ValueError(
                    "WEBHOOK_ALLOW_INSECURE недопустим при ENVIRONMENT=production: "
                    "данные заявки уходили бы получателю открытым текстом"
                )
            if self.OIDC_ALLOW_INSECURE:
                raise ValueError(
                    "OIDC_ALLOW_INSECURE недопустим при ENVIRONMENT=production: "
                    "по незащищённому каналу уходит код авторизации"
                )
            if self.LDAP_ALLOW_INSECURE:
                raise ValueError(
                    "LDAP_ALLOW_INSECURE недопустим при ENVIRONMENT=production: "
                    "пароль пользователя уходит серверу, подлинность которого не проверена"
                )
        return self

    @property
    def retry_policy(self) -> RetryPolicy:
        """Собрать политику повторов для воркера уведомлений."""
        return RetryPolicy(
            max_attempts=self.NOTIFY_MAX_ATTEMPTS,
            base_seconds=self.NOTIFY_RETRY_BASE_SECONDS,
            factor=self.NOTIFY_RETRY_FACTOR,
            max_seconds=self.NOTIFY_RETRY_MAX_SECONDS,
            jitter_ratio=self.NOTIFY_RETRY_JITTER,
        )

    @property
    def oidc_redirect_uri(self) -> str:
        """Адрес возврата, который регистрируется у провайдера.

        Собирается из настроек, а не берётся из запроса: `redirect_uri`,
        принятый от клиента, — это открытое перенаправление, по которому код
        авторизации уезжает на чужой адрес.
        """
        return f"{self.public_base_url}{self.OIDC_REDIRECT_PATH}"

    @property
    def email_enabled(self) -> bool:
        """Настроен ли канал электронной почты."""
        return bool(self.SMTP_HOST)

    @property
    def inbox_enabled(self) -> bool:
        """Настроен ли приём заявок по почте."""
        return bool(self.IMAP_HOST and self.IMAP_USERNAME)

    @property
    def embeddings_enabled(self) -> bool:
        """Настроен ли поставщик эмбеддингов."""
        return bool(self.EMBEDDING_BASE_URL)

    @property
    def llm_provider(self) -> LlmProvider | None:
        """Выбранный поставщик генеративной модели.

        ``None`` означает «не настроен». Опечатка сюда не дойдёт: список
        значений закреплён типом, и приложение падает на старте — молча
        выключенная функция выглядела бы для администратора так же, как
        работающая.
        """
        return LlmProvider(self.LLM_PROVIDER) if self.LLM_PROVIDER else None

    @property
    def llm_enabled(self) -> bool:
        """Настроена ли генеративная помощь.

        Локальному поставщику ключ не нужен, облачному — обязателен: без него
        кнопка появилась бы, а ответ приходил бы отказом в доступе.
        """
        provider = self.llm_provider
        if provider is None:
            return False
        if provider is LlmProvider.ANTHROPIC:
            return self.LLM_API_KEY is not None
        return bool(self.LLM_BASE_URL)

    @property
    def telegram_enabled(self) -> bool:
        """Настроен ли бот Telegram."""
        return self.TELEGRAM_BOT_TOKEN is not None

    @property
    def mail_domain(self) -> str:
        """Домен для идентификаторов исходящих писем.

        Берётся из адреса отправителя: он же стоит в ``From``, и получатель
        видит согласованные значения.
        """
        return self.SMTP_FROM.partition("@")[2] or "helpdesk.local"

    @property
    def public_base_url(self) -> str:
        """Внешний адрес системы без завершающего слэша."""
        return str(self.PUBLIC_BASE_URL).rstrip("/")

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
