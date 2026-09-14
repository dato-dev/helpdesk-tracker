"""Схемы входящих интеграций (M13)."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.domain.alerts import AlertStatus
from app.domain.channels import ChannelKind


class AlertIn(BaseModel):
    """Один алерт в сообщении Alertmanager.

    Поля перечислены не все: из документа берётся только то, что нужно для
    инцидента. Остальное (``receiver``, ``externalURL``, ``groupLabels``)
    приходит и отбрасывается — описывать его значило бы обещать поддержку.
    """

    model_config = ConfigDict(extra="ignore")

    status: AlertStatus
    labels: dict[str, str] = Field(default_factory=dict)
    annotations: dict[str, str] = Field(default_factory=dict)
    # Отпечаток считает Alertmanager от набора меток; он одинаков у всех
    # повторов одного алерта и потому служит ключом дедупликации.
    fingerprint: Annotated[str, StringConstraints(min_length=1, max_length=64)]
    startsAt: str | None = None  # noqa: N815 — имя поля задано Alertmanager
    generatorURL: str | None = None  # noqa: N815 — имя поля задано Alertmanager


class AlertmanagerIn(BaseModel):
    """Сообщение вебхука Alertmanager (версия 4)."""

    model_config = ConfigDict(
        extra="ignore",
        json_schema_extra={
            "examples": [
                {
                    "version": "4",
                    "status": "firing",
                    "alerts": [
                        {
                            "status": "firing",
                            "fingerprint": "9f2c1a4b7e0d3856",
                            "labels": {
                                "alertname": "HelpdeskWorkerStalled",
                                "severity": "critical",
                                "loop": "notifications",
                            },
                            "annotations": {"summary": "Фоновый цикл не завершал проход успешно"},
                        }
                    ],
                }
            ]
        },
    )

    version: str | None = None
    status: AlertStatus | None = None
    groupKey: str | None = None  # noqa: N815 — имя поля задано Alertmanager
    alerts: list[AlertIn] = Field(default_factory=list)


class AlertReportOut(BaseModel):
    """Итог разбора сообщения.

    Возвращается Alertmanager'у в теле ответа: он его не читает, но при разборе
    инцидента это первое, что смотрят в журнале прокси.
    """

    created: int = Field(description="Заведено новых инцидентов")
    duplicated: int = Field(description="Повторов, по которым инцидент уже есть")
    closed: int = Field(description="Закрыто по разрешению алерта")
    skipped: int = Field(description="Пропущено: разрешение неизвестного алерта")


class MattermostCommandOut(BaseModel):
    """Ответ на slash-команду Mattermost.

    ``ephemeral`` означает, что сообщение видит только вызвавший команду: ответ
    бота в общем канале — шум для остальных.
    """

    response_type: str = "ephemeral"
    text: str


class ChannelLinkCodeOut(BaseModel):
    """Одноразовый код привязки чата к учётной записи."""

    code: str = Field(description="Отправьте боту командой /link")
    expires_in: int = Field(description="Срок жизни кода в секундах")


class ChannelLinkOut(BaseModel):
    """Привязанный внешний собеседник."""

    model_config = ConfigDict(from_attributes=True)

    channel: ChannelKind
    external_id: str
    display_name: str | None
    created_at: datetime


class TrackerEventOut(BaseModel):
    """Итог разбора вебхука трекера.

    Возвращается трекеру в теле ответа: он его не читает, но при разборе
    неполадки это первое, что видно в его собственном журнале доставок.
    """

    outcome: str = Field(description="Что сделано с событием: comment, status, echo, duplicate, …")
