"""Приём вебхуков трекеров: выбор разбора по виду соединения (M12).

Форма вебхука, способ подтвердить подлинность и имена заголовков у каждого
трекера свои. Здесь — единственное место, где эти различия перечислены; выше по
течению приёмник о них не знает и работает с уже приведённым событием.

Разбор выбирается по виду соединения, а не по присланным заголовкам: иначе
достаточно было бы прислать «чужие» заголовки, чтобы попасть на другую проверку
подлинности.

``assert_never`` в конце каждой развилки — не украшение: он превращает добавление
нового ``TrackerKind`` без разбора его вебхука в ошибку сборки, а не в молчаливое
«ничего не принято».
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, assert_never

from app.domain.trackers import TrackerKind
from app.integrations.trackers import github, gitlab, jira

if TYPE_CHECKING:
    from collections.abc import Mapping

    from app.integrations.trackers.base import InboundEvent


def verify(kind: TrackerKind, secret: str, body: bytes, headers: Mapping[str, str]) -> bool:
    """Проверить подлинность вебхука.

    У GitHub и Jira это подпись HMAC по телу — обе следуют WebSub и отличаются
    только именем заголовка. У GitLab подписи нет вовсе: он присылает сам
    секрет. Последнее слабее, но выбор тут не наш.
    """
    match kind:
        case TrackerKind.GITHUB:
            return github.verify(secret, body, headers)
        case TrackerKind.GITLAB:
            return gitlab.verify(secret, body, headers)
        case TrackerKind.JIRA:
            return jira.verify(secret, body, headers)
    assert_never(kind)


def delivery_id(kind: TrackerKind, headers: Mapping[str, str]) -> str | None:
    """Взять идентификатор доставки.

    Без него повтор не отличить от нового события, а повторяют доставку все три
    трекера при любом сомнении в успехе.
    """
    match kind:
        case TrackerKind.GITHUB:
            return github.delivery_id(headers)
        case TrackerKind.GITLAB:
            return gitlab.delivery_id(headers)
        case TrackerKind.JIRA:
            return jira.delivery_id(headers)
    assert_never(kind)


def parse(kind: TrackerKind, document: dict[str, Any], headers: Mapping[str, str]) -> InboundEvent:
    """Привести вебхук к общему виду."""
    match kind:
        case TrackerKind.GITHUB:
            return github.parse(document, headers)
        case TrackerKind.GITLAB:
            return gitlab.parse(document, headers)
        case TrackerKind.JIRA:
            return jira.parse(document, headers)
    assert_never(kind)
