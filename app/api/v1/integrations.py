"""Входящие интеграции: Alertmanager и Mattermost (M13).

Оба эндпоинта открыты для сессии системы, но не для кого угодно: у каждого своя
проверка подлинности — общий секрет, который настраивают вместе с самой
интеграцией. Наш токен предъявить они не могут: Alertmanager и Mattermost о нём
не знают и знать не должны.

Публичность здесь — осознанное решение, подтверждённое явным списком в
``tests/api/test_authentication_required.py``.
"""

from __future__ import annotations

import json
from typing import Annotated
from urllib.parse import parse_qsl

from fastapi import APIRouter, Header, Request, status
from loguru import logger

from app.core.config import settings
from app.core.deps import DbDep, ValkeyDep
from app.core.errors import AuthenticationError, RuleViolationError
from app.domain import secrets as secrets_domain
from app.domain.alerts import Alert
from app.integrations.trackers import inbound
from app.repositories import trackers as trackers_repo
from app.schemas.integrations import (
    AlertmanagerIn,
    AlertReportOut,
    MattermostCommandOut,
    TrackerEventOut,
)
from app.services import alerts as alerts_service
from app.services import mattermost as mattermost_service
from app.services import trackers as trackers_service

router = APIRouter()

# Предел тела slash-команды. Mattermost шлёт десяток коротких полей; всё, что
# заметно больше, — не команда.
MAX_FORM_BYTES = 64 * 1024


def _check_alert_token(header: str | None) -> None:
    """Проверить общий секрет Alertmanager."""
    expected = settings.ALERTMANAGER_TOKEN
    if expected is None:
        # Приёмник без токена — открытый способ засорить очередь поддержки, и
        # включать его «пока без авторизации» нельзя.
        raise AuthenticationError("Приёмник алертов не настроен")

    prefix = "Bearer "
    token = header[len(prefix) :] if header and header.startswith(prefix) else ""
    if not secrets_domain.matches(expected.get_secret_value(), token):
        logger.warning("Alertmanager: неверный токен")
        raise AuthenticationError("Неверный токен")


@router.post(
    "/alertmanager",
    response_model=AlertReportOut,
    status_code=status.HTTP_202_ACCEPTED,
    operation_id="receiveAlertmanager",
    summary="Принять алерты Prometheus",
)
async def receive_alertmanager(
    payload: AlertmanagerIn,
    db: DbDep,
    valkey: ValkeyDep,
    authorization: Annotated[str | None, Header()] = None,
) -> AlertReportOut:
    """Завести инциденты по активным алертам и закрыть по разрешённым.

    Дедупликация идёт по ``fingerprint``: Alertmanager повторяет сообщение, пока
    алерт активен, и без неё за ночь недоступности накопились бы сотни
    одинаковых заявок.

    Ответ 202, а не 201: часть алертов могла оказаться повторами, и «создано»
    было бы неправдой.
    """
    _check_alert_token(authorization)

    report = await alerts_service.handle(
        db,
        valkey,
        [
            Alert(
                fingerprint=item.fingerprint,
                status=item.status,
                labels=item.labels,
                annotations=item.annotations,
                starts_at=item.startsAt,
                generator_url=item.generatorURL,
            )
            for item in payload.alerts
        ],
    )
    return AlertReportOut(
        created=report.created,
        duplicated=report.duplicated,
        closed=report.closed,
        skipped=report.skipped,
    )


def _parse_form(body: bytes) -> dict[str, str]:
    """Разобрать тело ``application/x-www-form-urlencoded``.

    Размер ограничен явно: тело сюда приходит целиком в память, а slash-команда
    Mattermost не бывает большой. Без предела приёмник открыт для исчерпания
    памяти запросом на сотни мегабайт.
    """
    if len(body) > MAX_FORM_BYTES:
        raise RuleViolationError("Тело команды слишком велико")
    return dict(parse_qsl(body.decode("utf-8", errors="replace"), keep_blank_values=True))


@router.post(
    "/mattermost/command",
    response_model=MattermostCommandOut,
    operation_id="receiveMattermostCommand",
    summary="Принять slash-команду Mattermost",
)
async def receive_mattermost_command(
    request: Request, db: DbDep, valkey: ValkeyDep
) -> MattermostCommandOut:
    """Обработать команду и ответить вызвавшему её.

    Тело приходит формой ``application/x-www-form-urlencoded``: так устроены
    slash-команды Mattermost. Разбирается оно стандартной библиотекой, а не
    объявлением ``Form()`` и не ``request.form()``: и то и другое требует пакета
    ``python-multipart``. Заводить зависимость с историей отказов в обслуживании
    ради одного эндпоинта, который multipart не принимает вовсе, не стоит —
    ``parse_qsl`` решает задачу целиком.

    Ответ виден только вызвавшему: сообщение бота в общем канале — шум для
    остальных.
    """
    form = _parse_form(await request.body())
    command = mattermost_service.Command(
        token=form.get("token", ""),
        user_id=form.get("user_id", ""),
        user_name=form.get("user_name") or None,
        text=form.get("text", ""),
    )
    mattermost_service.verify(command)
    return MattermostCommandOut(text=await mattermost_service.handle(db, valkey, command))


# Предел тела вебхука. GitHub присылает документы в десятки килобайт; сотни
# мегабайт означают не событие, а попытку исчерпать память.
MAX_WEBHOOK_BYTES = 2 * 1024 * 1024


@router.post(
    "/trackers/{code}",
    response_model=TrackerEventOut,
    status_code=status.HTTP_202_ACCEPTED,
    operation_id="receiveTrackerWebhook",
    summary="Принять вебхук трекера задач",
)
async def receive_tracker_webhook(
    code: str, request: Request, db: DbDep, valkey: ValkeyDep
) -> TrackerEventOut:
    """Применить событие трекера к связанной заявке.

    Соединение опознаётся кодом из адреса, а не числовым идентификатором:
    последний подсказывает, сколько интеграций заведено, и перебирается. По
    нему же выбирается разбор: заголовки и способ подтвердить подлинность у
    трекеров разные, и знает о них только ``integrations.trackers.inbound``.

    Тело читается сырым — до разбора JSON: подпись GitHub считается по байтам, а
    пересобранный документ отличается от присланного пробелами и порядком
    ключей.

    Ответ 202, а не 200: событие могло ничего не изменить — например, оказаться
    нашим же эхом, — и «обработано» было бы неправдой.
    """
    connection = await trackers_repo.connection_by_code(db, code)
    if connection is None or not connection.is_active:
        # Один ответ на неизвестный код и на отключённое соединение: различать
        # их значило бы подтверждать существование интеграции перебором.
        raise AuthenticationError("Трекер не найден")

    body = await request.body()
    if len(body) > MAX_WEBHOOK_BYTES:
        raise RuleViolationError("Тело вебхука слишком велико")

    secret = connection.webhook_secret
    if not secret or not inbound.verify(connection.kind, secret, body, request.headers):
        logger.warning("Трекер {code}: вебхук не прошёл проверку", code=code)
        raise AuthenticationError("Вебхук не принят")

    if not inbound.delivery_id(connection.kind, request.headers):
        # Без идентификатора доставки повтор не отличить от нового события.
        raise RuleViolationError("Отсутствует идентификатор доставки")

    try:
        document = json.loads(body)
    except ValueError as exc:
        raise RuleViolationError("Тело вебхука не разобрано как JSON") from exc
    if not isinstance(document, dict):
        raise RuleViolationError("Тело вебхука не является документом")

    event = inbound.parse(connection.kind, document, request.headers)
    outcome = await trackers_service.apply_event(db, valkey, connection, event)
    return TrackerEventOut(outcome=str(outcome))
