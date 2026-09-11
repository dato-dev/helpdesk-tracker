"""Расписание приёма заявок из почты и Telegram (M13).

Проверяется не разбор письма и не разбор команды — они закрыты отдельно, — а
поведение цикла вокруг них: что происходит с недоступным сервером, с одним
испорченным сообщением среди целых и с подтверждением уже разобранного.

Обе внешние системы заменены заглушками: поднять IMAP-сервер и Bot API рядом с
быстрыми тестами нельзя, а проверяется здесь наш код, а не их.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from pydantic import SecretStr

from app.core.config import settings
from app.domain.channels import ChannelKind
from app.integrations.imap import ImapError, InboundMessage
from app.integrations.telegram import TelegramClient, TelegramError, Update
from app.repositories import users as users_repo
from app.services import channels as channels_service
from app.services import inbox as inbox_service
from app.services import telegram as telegram_service
from app.workers import inbox as inbox_worker
from app.workers import telegram as telegram_worker

if TYPE_CHECKING:
    from fakeredis import FakeAsyncValkey
    from sqlalchemy.ext.asyncio import AsyncSession

CHAT_ID = 918273645


class FakeImap:
    """Ящик, отдающий заранее заданные письма."""

    def __init__(self, messages: list[InboundMessage], *, error: str | None = None) -> None:
        self._messages = messages
        self._error = error
        self.seen: list[str] = []

    async def fetch(self, limit: int) -> list[InboundMessage]:
        """Отдать порцию писем."""
        if self._error is not None:
            raise ImapError(self._error)
        return self._messages[:limit]

    async def mark_seen(self, uids: list[str]) -> None:
        """Запомнить, что помечено разобранным."""
        self.seen.extend(uids)


class FakeBot:
    """Bot API, отдающий заранее заданные обновления."""

    def __init__(self, updates: list[Update], *, send_error: str | None = None) -> None:
        self._updates = updates
        self._send_error = send_error
        self.offsets: list[int | None] = []
        self.sent: list[tuple[int, str]] = []

    async def poll(self, offset: int | None) -> list[Update]:
        """Отдать порцию обновлений, запомнив запрошенное смещение."""
        self.offsets.append(offset)
        return self._updates

    async def send(self, chat_id: int, text: str) -> None:
        """Записать ответ собеседнику."""
        if self._send_error is not None:
            raise TelegramError(self._send_error)
        self.sent.append((chat_id, text))


def _message(uid: str, **overrides: object) -> InboundMessage:
    """Письмо от известного отправителя."""
    fields: dict[str, object] = {
        "uid": uid,
        "message_id": f"<{uid}@mail.example.com>",
        "sender": "user@example.com",
        "subject": "Не работает принтер",
        "body": "Не печатает в 302 кабинете",
        "headers": {"From": "user@example.com"},
    }
    return InboundMessage(**{**fields, **overrides})  # type: ignore[arg-type]


@pytest.fixture
def mailbox(monkeypatch: pytest.MonkeyPatch) -> None:
    """Включить приём почты."""
    monkeypatch.setattr(settings, "IMAP_HOST", "imap.example.com")
    monkeypatch.setattr(settings, "IMAP_USERNAME", "helpdesk@example.com")


def _use(monkeypatch: pytest.MonkeyPatch, client: FakeImap) -> None:
    """Подставить заглушку ящика вместо настоящего клиента."""
    monkeypatch.setattr(inbox_worker, "ImapClient", lambda _settings: client)


# --- Проход по ящику -------------------------------------------------------- #


@pytest.mark.usefixtures("mailbox")
async def test_parsed_mail_marked_seen(
    seeded_db: AsyncSession, valkey: FakeAsyncValkey, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Разобранное письмо помечается прочитанным."""
    imap = FakeImap([_message("101")])
    _use(monkeypatch, imap)

    report = await inbox_worker.fetch_once(seeded_db, valkey)

    assert report.tickets == 1
    assert imap.seen == ["101"]


@pytest.mark.usefixtures("mailbox")
async def test_unavailable_mailbox_does_not_break_worker(
    seeded_db: AsyncSession, valkey: FakeAsyncValkey, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Недоступный ящик не роняет проход.

    Остальные циклы воркера — доставка уведомлений и контроль сроков — к почте
    отношения не имеют и останавливаться из-за неё не должны.
    """
    _use(monkeypatch, FakeImap([], error="соединение отклонено"))

    report = await inbox_worker.fetch_once(seeded_db, valkey)
    assert report.failed == 1


@pytest.mark.usefixtures("mailbox")
async def test_broken_mail_does_not_stop_the_rest(
    seeded_db: AsyncSession, valkey: FakeAsyncValkey, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Одно неразобранное письмо не останавливает разбор остальных.

    Прочитанным оно при этом не помечается: разберём при следующем проходе,
    когда причина, возможно, устранится.
    """
    broken, good = _message("201"), _message("202")
    imap = FakeImap([broken, good])
    _use(monkeypatch, imap)

    original = inbox_service.process

    async def failing(db: object, vk: object, message: InboundMessage) -> object:
        if message.uid == "201":
            raise RuntimeError("испорченное письмо")
        return await original(db, vk, message)  # type: ignore[arg-type]

    monkeypatch.setattr(inbox_service, "process", failing)

    report = await inbox_worker.fetch_once(seeded_db, valkey)

    assert report.failed == 1
    assert report.tickets == 1
    assert imap.seen == ["202"]


@pytest.mark.usefixtures("mailbox")
async def test_skipped_mail_still_marked_seen(
    seeded_db: AsyncSession, valkey: FakeAsyncValkey, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Пропущенное по правилам письмо тоже помечается прочитанным.

    Иначе автоответчик, письмо которого мы намеренно не разбираем, возвращался
    бы в каждой выборке до конца времён.
    """
    imap = FakeImap([_message("301", headers={"From": "robot@example.com", "Precedence": "bulk"})])
    _use(monkeypatch, imap)

    report = await inbox_worker.fetch_once(seeded_db, valkey)

    assert report.skipped == 1
    assert imap.seen == ["301"]


async def test_disabled_inbox_is_not_polled(
    seeded_db: AsyncSession, valkey: FakeAsyncValkey, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ненастроенный ящик не опрашивается вовсе."""
    monkeypatch.setattr(settings, "IMAP_HOST", "")

    def _forbidden(_settings: object) -> None:
        raise AssertionError("ящик не настроен, обращаться к нему нельзя")

    monkeypatch.setattr(inbox_worker, "ImapClient", _forbidden)

    report = await inbox_worker.fetch_once(seeded_db, valkey)
    assert report.tickets == 0


# --- Длинный опрос Telegram --------------------------------------------------- #


async def test_offset_survives_restart(seeded_db: AsyncSession, valkey: FakeAsyncValkey) -> None:
    """Смещение хранится в Valkey, а не в памяти процесса.

    Telegram выдаёт неподтверждённые обновления сутки: после перезапуска воркер
    иначе разобрал бы их заново и завёл вторые заявки.
    """
    bot = FakeBot([Update(update_id=17, chat_id=CHAT_ID, text="/help")])
    handled = await telegram_worker.poll_once(seeded_db, valkey, bot)  # type: ignore[arg-type]

    assert handled == 1
    assert bot.offsets == [None]

    # Второй проход — уже с подтверждением: на единицу больше последнего
    # разобранного, как требует Bot API.
    await telegram_worker.poll_once(seeded_db, valkey, bot)  # type: ignore[arg-type]
    assert bot.offsets[1] == 18


async def test_reply_sent_to_the_same_chat(
    seeded_db: AsyncSession, valkey: FakeAsyncValkey
) -> None:
    """Ответ уходит тому, кто написал."""
    bot = FakeBot([Update(update_id=1, chat_id=CHAT_ID, text="/help")])
    await telegram_worker.poll_once(seeded_db, valkey, bot)  # type: ignore[arg-type]

    assert bot.sent == [(CHAT_ID, telegram_service.HELP)]


async def test_unavailable_bot_api_does_not_break_worker(
    seeded_db: AsyncSession, valkey: FakeAsyncValkey
) -> None:
    """Недоступный Bot API не роняет проход.

    За прокси это обычное дело, и останавливать из-за него остальные циклы
    нельзя.
    """

    class Unavailable(FakeBot):
        async def poll(self, offset: int | None) -> list[Update]:
            raise TelegramError("прокси не отвечает")

    handled = await telegram_worker.poll_once(
        seeded_db,
        valkey,
        Unavailable([]),  # type: ignore[arg-type]
    )
    assert handled == 0


async def test_undelivered_reply_still_confirms_update(
    seeded_db: AsyncSession, valkey: FakeAsyncValkey
) -> None:
    """Недоставленный ответ не отменяет подтверждения обновления.

    Собеседник мог заблокировать бота. Повторять разбор бессмысленно: заявка уже
    заведена, и повтор завёл бы вторую.
    """
    user = await users_repo.get_by_email(seeded_db, "user@example.com")
    assert user is not None
    await channels_service.link(
        seeded_db,
        ChannelKind.TELEGRAM,
        external_id=str(CHAT_ID),
        user_id=user.id,
        display_name=None,
    )

    bot = FakeBot(
        [Update(update_id=5, chat_id=CHAT_ID, text="/new не работает вайфай")],
        send_error="бот заблокирован собеседником",
    )
    await telegram_worker.poll_once(seeded_db, valkey, bot)  # type: ignore[arg-type]

    assert await valkey.get("telegram:offset") == "6"


async def test_empty_batch_leaves_offset_alone(
    seeded_db: AsyncSession, valkey: FakeAsyncValkey
) -> None:
    """Пустая выборка смещение не трогает."""
    await telegram_worker.poll_once(seeded_db, valkey, FakeBot([]))  # type: ignore[arg-type]
    assert await valkey.get("telegram:offset") is None


async def test_disabled_bot_is_not_built(monkeypatch: pytest.MonkeyPatch) -> None:
    """Без токена цикл опроса не поднимается вовсе."""
    monkeypatch.setattr(settings, "TELEGRAM_BOT_TOKEN", None)
    assert await telegram_worker.build_client() is None


async def test_bot_built_when_configured(monkeypatch: pytest.MonkeyPatch) -> None:
    """Настроенный бот собирается даже при недоступном Bot API.

    Проверка связи при запуске — предупреждение в журнале, а не условие работы:
    прокси может подняться позже воркера.
    """
    monkeypatch.setattr(settings, "TELEGRAM_BOT_TOKEN", SecretStr("123456:test-token"))

    async def unreachable(self: object) -> str:
        raise TelegramError("прокси не отвечает")

    monkeypatch.setattr("app.integrations.telegram.TelegramClient.check", unreachable)

    client = await telegram_worker.build_client()
    assert client is not None
    await client.aclose()


async def test_broken_proxy_address_does_not_leak(monkeypatch: pytest.MonkeyPatch) -> None:
    """Неразобранный адрес прокси не выносит наружу учётные данные.

    Сообщение исходного исключения содержит адрес целиком, а в адресе прокси
    стоит пароль. Воркер при этом не падает: цикл просто не поднимается.
    """
    monkeypatch.setattr(settings, "TELEGRAM_BOT_TOKEN", SecretStr("123456:test-token"))
    monkeypatch.setattr(settings, "TELEGRAM_PROXY_URL", SecretStr("://login:s3cret@broken"))

    with pytest.raises(TelegramError) as failure:
        TelegramClient(settings)

    assert "s3cret" not in str(failure.value)
