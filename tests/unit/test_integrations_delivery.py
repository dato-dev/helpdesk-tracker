"""Разбор отказов доставки.

Ключевое различие всей подсистемы уведомлений — между отказом, который имеет
смысл повторить, и отказом, который повторять бессмысленно. Ошибка именно здесь
не видна ни по логам, ни по метрикам сразу: система либо шесть раз стучится по
несуществующему адресу, либо сдаётся после первого разрыва соединения.

SMTP-сервер и получатель webhook подменены. Это не отступление от правила «не
мокать то, что можно поднять»: проверяется наше отображение чужих ошибок в
решение «повторять или нет», а настоящий сервер не отдаст по требованию ни код
550, ни разрыв соединения в нужный момент.
"""

from __future__ import annotations

import smtplib
from dataclasses import replace
from typing import TYPE_CHECKING, Any

import httpx
import pytest

from app.core.config import Settings
from app.domain.notifications import NotificationChannel
from app.integrations.base import Delivery, DeliveryError, PermanentDeliveryError, UnavailableSender
from app.integrations.email import EmailSender
from app.integrations.registry import SenderRegistry
from app.integrations.webhook import WebhookSender, allowed_schemes, validate_url
from tests.conftest import VALID_DB_URL, VALID_SECRET

if TYPE_CHECKING:
    from email.message import EmailMessage

WEBHOOK = Delivery(
    delivery_id=42,
    channel=NotificationChannel.WEBHOOK,
    recipient="https://ops.example.com/hook",
    subject="ticket.created",
    body='{"event":"ticket.created"}',
    secret="секрет-подписи-достаточной-длины",
)


def _settings(**overrides: Any) -> Settings:
    """Настройки с обязательными полями и точечными изменениями.

    ``_env_file=None``: иначе значения подтягиваются из ``.env`` разработчика, и
    тест начинает зависеть от того, какие каналы у него настроены на машине. В
    CI файла нет, поэтому расхождение проявлялось бы только локально — то есть
    там, где его труднее всего объяснить.
    """
    return Settings(
        _env_file=None,
        DATABASE_URL=VALID_DB_URL,  # type: ignore[arg-type]
        JWT_SECRET=VALID_SECRET,  # type: ignore[arg-type]
        ENVIRONMENT="ci",
        **overrides,
    )


# --- Ответы получателя webhook ---------------------------------------------- #


@pytest.mark.parametrize("code", [200, 201, 202, 204])
def test_success_codes_complete_delivery(code: int) -> None:
    """Любой 2xx означает, что получатель принял событие."""
    WebhookSender._check(httpx.Response(code))


@pytest.mark.parametrize("code", [408, 425, 429, 500, 502, 503, 504])
def test_transient_codes_are_retried(code: int) -> None:
    """Перегрузка и внутренний сбой получателя — повод повторить."""
    with pytest.raises(DeliveryError) as failure:
        WebhookSender._check(httpx.Response(code))
    assert not isinstance(failure.value, PermanentDeliveryError)


@pytest.mark.parametrize("code", [400, 401, 403, 404, 410, 422])
def test_client_errors_are_final(code: int) -> None:
    """Получатель понял запрос и принимать отказался — повторы не помогут."""
    with pytest.raises(PermanentDeliveryError):
        WebhookSender._check(httpx.Response(code))


@pytest.mark.parametrize("code", [301, 302, 307])
def test_redirects_are_not_followed(code: int) -> None:
    """За перенаправлением не идём.

    Редирект увёл бы подписанное тело на адрес, которого администратор не
    настраивал: подпись подтвердила бы подлинность отправителя кому угодно.
    """
    with pytest.raises(PermanentDeliveryError):
        WebhookSender._check(httpx.Response(code))


# --- Адрес получателя -------------------------------------------------------- #


def test_plain_http_rejected_by_default() -> None:
    """Незащищённый адрес отвергается: тело ушло бы открытым текстом."""
    with pytest.raises(ValueError, match="недопустима"):
        validate_url("http://ops.example.com/hook", _settings())


def test_plain_http_allowed_when_explicitly_permitted() -> None:
    """Послабление существует и включается осознанно — для стенда без TLS."""
    validate_url("http://ops.example.com/hook", _settings(WEBHOOK_ALLOW_INSECURE=True))


@pytest.mark.parametrize("url", ["file:///etc/passwd", "gopher://host/1", "ftp://host/f"])
def test_exotic_schemes_rejected(url: str) -> None:
    """Схема, отличная от http(s), отсекается до отправки."""
    with pytest.raises(ValueError, match="недопустима"):
        validate_url(url, _settings(WEBHOOK_ALLOW_INSECURE=True))


def test_url_without_host_rejected() -> None:
    """Адрес без узла отправить некуда."""
    with pytest.raises(ValueError, match="узел"):
        validate_url("https:///hook", _settings())


def test_allowed_schemes_follow_configuration() -> None:
    """Набор разрешённых схем определяется настройкой, а не константой."""
    assert allowed_schemes(_settings()) == {"https"}
    assert allowed_schemes(_settings(WEBHOOK_ALLOW_INSECURE=True)) == {"http", "https"}


async def test_webhook_without_secret_is_not_sent() -> None:
    """Без секрета webhook не уходит: неподписанное сообщение бесполезно."""
    sender = WebhookSender(_settings())
    try:
        with pytest.raises(PermanentDeliveryError, match="секрет"):
            await sender.send(replace(WEBHOOK, secret=None))
    finally:
        await sender.aclose()


async def test_signature_headers_accompany_request() -> None:
    """Запрос несёт подпись, отметку времени и идентификатор доставки."""
    seen: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(request.headers)
        assert request.content == WEBHOOK.body.encode()
        return httpx.Response(200)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    sender = WebhookSender(_settings(), client=client)
    try:
        await sender.send(WEBHOOK)
    finally:
        await sender.aclose()

    assert seen["x-helpdesk-signature"].startswith("sha256=")
    assert seen["x-helpdesk-timestamp"].isdigit()
    assert seen["x-helpdesk-delivery"] == "42"
    assert seen["x-helpdesk-event"] == ""


async def test_network_failure_is_retryable() -> None:
    """Обрыв связи — временная причина."""

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("соединение отклонено")

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    sender = WebhookSender(_settings(), client=client)
    try:
        with pytest.raises(DeliveryError) as failure:
            await sender.send(WEBHOOK)
    finally:
        await sender.aclose()
    assert not isinstance(failure.value, PermanentDeliveryError)


# --- Отправка почты ---------------------------------------------------------- #


class _FakeSMTP:
    """Клиент SMTP, отвечающий заданной ошибкой."""

    error: BaseException | None = None
    sent: list[EmailMessage] = []  # noqa: RUF012 — общий на класс по замыслу

    def __init__(self, host: str, port: int, timeout: float) -> None:
        self.host = host

    def __enter__(self) -> _FakeSMTP:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def starttls(self, context: object) -> None:
        return None

    def login(self, username: str, password: str) -> None:
        return None

    def send_message(self, message: EmailMessage) -> None:
        failure = type(self).error
        if failure is not None:
            raise failure
        type(self).sent.append(message)


@pytest.fixture
def smtp(monkeypatch: pytest.MonkeyPatch) -> type[_FakeSMTP]:
    """Подменить SMTP-клиент и сбросить его состояние."""
    _FakeSMTP.error = None
    _FakeSMTP.sent = []
    monkeypatch.setattr(smtplib, "SMTP", _FakeSMTP)
    return _FakeSMTP


LETTER = Delivery(
    delivery_id=7,
    channel=NotificationChannel.EMAIL,
    recipient="agent@example.com",
    subject="Заявка #7: новый комментарий",
    body="Открыть заявку: https://helpdesk.example/tickets/7",
)


async def test_letter_carries_addresses_and_subject(smtp: type[_FakeSMTP]) -> None:
    """Письмо собрано с отправителем, получателем и темой."""
    await EmailSender(_settings(SMTP_HOST="smtp.example.com")).send(LETTER)

    message = smtp.sent[0]
    assert message["To"] == "agent@example.com"
    assert message["Subject"] == LETTER.subject
    assert "helpdesk@example.com" in str(message["From"])
    # Идентификатор доставки: по нему письмо в журнале почтового сервера
    # сопоставляется со строкой очереди.
    assert message["X-Helpdesk-Delivery"] == "7"


async def test_permanent_smtp_code_is_final(smtp: type[_FakeSMTP]) -> None:
    """Код 5xx означает окончательный отказ (RFC 5321 §4.2.1)."""
    smtp.error = smtplib.SMTPResponseException(550, b"mailbox unavailable")
    with pytest.raises(PermanentDeliveryError):
        await EmailSender(_settings(SMTP_HOST="smtp.example.com")).send(LETTER)


async def test_transient_smtp_code_is_retried(smtp: type[_FakeSMTP]) -> None:
    """Код 4xx временный: сервер занят, попробуем позже."""
    smtp.error = smtplib.SMTPResponseException(451, b"try again later")
    with pytest.raises(DeliveryError) as failure:
        await EmailSender(_settings(SMTP_HOST="smtp.example.com")).send(LETTER)
    assert not isinstance(failure.value, PermanentDeliveryError)


async def test_refused_recipient_is_final(smtp: type[_FakeSMTP]) -> None:
    """Отвергнутый адрес не станет существующим через час."""
    smtp.error = smtplib.SMTPRecipientsRefused({"agent@example.com": (550, b"no such user")})
    with pytest.raises(PermanentDeliveryError):
        await EmailSender(_settings(SMTP_HOST="smtp.example.com")).send(LETTER)


async def test_connection_failure_is_retried(smtp: type[_FakeSMTP]) -> None:
    """Сетевой сбой — повод повторить, а не признать недоставленным."""
    smtp.error = OSError("сервер недоступен")
    with pytest.raises(DeliveryError) as failure:
        await EmailSender(_settings(SMTP_HOST="smtp.example.com")).send(LETTER)
    assert not isinstance(failure.value, PermanentDeliveryError)


# --- Подбор отправителя ------------------------------------------------------ #


def test_unconfigured_email_fails_immediately() -> None:
    """Без SMTP_HOST канал почты отвечает окончательным отказом.

    Без настроек он не заработает и через час: шесть попыток лишь отложили бы
    запись в список недоставленных и скрыли настоящую причину.
    """
    registry = SenderRegistry(_settings())
    assert isinstance(registry.resolve(NotificationChannel.EMAIL), UnavailableSender)


def test_configured_email_uses_smtp() -> None:
    """С заданным хостом подбирается настоящий отправитель."""
    registry = SenderRegistry(_settings(SMTP_HOST="smtp.example.com"))
    assert isinstance(registry.resolve(NotificationChannel.EMAIL), EmailSender)


async def test_unimplemented_channel_is_not_retried() -> None:
    """Канал без интеграции сразу попадает в недоставленные, а не копит попытки."""
    registry = SenderRegistry(_settings())
    sender = registry.resolve(NotificationChannel.TELEGRAM)
    with pytest.raises(PermanentDeliveryError, match="недоступен"):
        await sender.send(LETTER)
    await registry.aclose()
