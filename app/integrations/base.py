"""Общий интерфейс доставки уведомлений.

Ключевое различие здесь — между отказом, который имеет смысл повторить, и
отказом, который повторять бессмысленно. Без него система ведёт себя одинаково
плохо в обе стороны: либо шесть раз стучится по несуществующему адресу почты,
либо сдаётся после первого разрыва соединения.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from app.domain.events import TicketEvent
    from app.domain.notifications import NotificationChannel


class DeliveryError(Exception):
    """Доставка не удалась, но попытку имеет смысл повторить.

    Сюда относятся сетевые сбои, таймауты и ответы вида «сервер занят»: причина
    внешняя и, как правило, временная.
    """


class PermanentDeliveryError(DeliveryError):
    """Доставка невозможна; повторять не следует.

    Несуществующий адрес, отвергнутое получателем тело, ненастроенный канал.
    Повторы здесь только откладывают момент, когда уведомление всё равно
    окажется в списке недоставленных, и создают нагрузку на чужую систему.
    """


@dataclass(frozen=True, slots=True)
class Delivery:
    """Единица доставки: что, куда и от чьего имени отправить.

    Намеренно не ORM-модель: слой интеграций не должен знать ни о сессии базы,
    ни о том, что уведомление вообще где-то хранится. Так отправитель
    проверяется вызовом с обычным объектом.
    """

    delivery_id: int
    channel: NotificationChannel
    recipient: str
    subject: str
    body: str
    event: TicketEvent | None = None
    # Секрет подписи. Заполнен только для webhook: у почты подписи нет.
    secret: str | None = None


class Sender(Protocol):
    """Отправитель уведомлений одного канала."""

    async def send(self, delivery: Delivery) -> None:
        """Доставить уведомление.

        Успех — возврат без исключения. Неудача — ``DeliveryError`` (повторим)
        или ``PermanentDeliveryError`` (не повторим).
        """
        ...


class SenderResolver(Protocol):
    """Источник отправителей по каналу.

    Воркер зависит от этой способности, а не от конкретного реестра: так его
    можно вызвать с любым набором отправителей, не поднимая SMTP-клиент и не
    открывая исходящих соединений.
    """

    def resolve(self, channel: NotificationChannel) -> Sender:
        """Вернуть отправителя для канала."""
        ...


class UnavailableSender:
    """Заглушка для канала, который не настроен.

    Отвечает постоянной ошибкой, а не временной: без настроек канал не заработает
    и через час, а шесть попыток лишь отложат запись в список недоставленных и
    скроют настоящую причину — незаполненную конфигурацию.
    """

    def __init__(self, channel: NotificationChannel, reason: str) -> None:
        self._channel = channel
        self._reason = reason

    async def send(self, delivery: Delivery) -> None:
        """Немедленно признать доставку невозможной."""
        raise PermanentDeliveryError(f"Канал {self._channel} недоступен: {self._reason}")
