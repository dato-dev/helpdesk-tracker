"""Заявки из мессенджеров: Telegram и Mattermost (M13).

Собеседника надо опознать: иначе бот либо принимает заявки от кого угодно, либо
не принимает ни от кого. Опознание идёт одноразовым кодом — ни адреса почты, ни
телефона мессенджер боту не сообщает.

Привязка **не даёт входа в систему**: она отвечает на вопрос «кто со мной
разговаривает», а не «какой у него пароль».
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from pydantic import SecretStr
from sqlalchemy import select

from app.core.config import settings
from app.core.errors import AuthenticationError
from app.db.models import ChannelLink, Ticket
from app.domain.channels import ChannelKind
from app.integrations.telegram import Update
from app.repositories import users as users_repo
from app.services import channels as channels_service
from app.services import mattermost as mattermost_service
from app.services import telegram as telegram_service
from tests import factories

if TYPE_CHECKING:
    from fakeredis import FakeAsyncValkey
    from httpx import AsyncClient
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.db.models import User

CHAT_ID = 918273645
MM_USER = "mm-user-abc123"
MM_TOKEN = "mattermost-slash-command-token"


def _update(text: str, chat_id: int = CHAT_ID) -> Update:
    """Сообщение боту."""
    return Update(update_id=1, chat_id=chat_id, text=text, sender_name="Иван Иванов")


def _command(text: str, token: str = MM_TOKEN) -> mattermost_service.Command:
    """Slash-команда Mattermost."""
    return mattermost_service.Command(token=token, user_id=MM_USER, user_name="ivanov", text=text)


async def _tickets(db: AsyncSession) -> list[Ticket]:
    """Все заявки в порядке создания."""
    rows = await db.execute(select(Ticket).order_by(Ticket.id))
    return list(rows.scalars().all())


async def _link_chat(
    db: AsyncSession, valkey: FakeAsyncValkey, channel: ChannelKind, external_id: str
) -> User:
    """Привязать чат к обычному пользователю, пройдя выдачу кода."""
    user = await users_repo.get_by_email(db, "user@example.com")
    assert user is not None
    code, _ = await channels_service.issue_code(valkey, user.id)

    if channel is ChannelKind.TELEGRAM:
        await telegram_service.handle(db, valkey, _update(f"/link {code}"))
    else:
        await mattermost_service.handle(db, valkey, _command(f"link {code}"))
    return user


@pytest.fixture(autouse=True)
def mattermost_token(monkeypatch: pytest.MonkeyPatch) -> None:
    """Включить приёмник slash-команд."""
    monkeypatch.setattr(settings, "MATTERMOST_COMMAND_TOKEN", SecretStr(MM_TOKEN))


# --- Выдача кода привязки --------------------------------------------------------- #


async def test_code_issued_to_signed_in_user(client: AsyncClient, as_user: dict[str, str]) -> None:
    """Код выдаётся там, где пользователь уже вошёл."""
    response = await client.post("/api/v1/auth/channels/telegram/code", headers=as_user)

    assert response.status_code == 200
    assert len(response.json()["code"]) == 8
    assert response.json()["expires_in"] == settings.CHANNEL_LINK_CODE_TTL_SECONDS


async def test_code_requires_session(client: AsyncClient) -> None:
    """Без токена код не выдаётся: иначе привязаться мог бы кто угодно."""
    assert (await client.post("/api/v1/auth/channels/telegram/code")).status_code == 401


async def test_code_alphabet_avoids_confusable_characters() -> None:
    """В коде нет символов, которые путают при переписывании с экрана."""
    for _ in range(50):
        assert not set(channels_service.generate_code()) & set("O0I1")


# --- Привязка чата ------------------------------------------------------------------ #


async def test_telegram_chat_linked_by_code(
    seeded_db: AsyncSession, valkey: FakeAsyncValkey
) -> None:
    """Код связывает чат с учётной записью."""
    user = await _link_chat(seeded_db, valkey, ChannelKind.TELEGRAM, str(CHAT_ID))

    rows = await seeded_db.execute(select(ChannelLink))
    link = rows.scalars().one()
    assert link.user_id == user.id
    assert link.external_id == str(CHAT_ID)
    assert link.channel == "telegram"


async def test_code_is_single_use(seeded_db: AsyncSession, valkey: FakeAsyncValkey) -> None:
    """Повторное применение кода не проходит.

    Иначе перехваченный код привязывал бы к учётной записи второй чат.
    """
    user = await users_repo.get_by_email(seeded_db, "user@example.com")
    assert user is not None
    code, _ = await channels_service.issue_code(valkey, user.id)

    first = await telegram_service.handle(seeded_db, valkey, _update(f"/link {code}"))
    second = await telegram_service.handle(seeded_db, valkey, _update(f"/link {code}", chat_id=111))

    assert "привязан" in first.text
    assert "не найден" in second.text


async def test_unknown_code_refused(seeded_db: AsyncSession, valkey: FakeAsyncValkey) -> None:
    """Выдуманный код не проходит.

    Ответ тот же, что на просроченный: различать их значило бы подсказывать
    перебирающему, что он на верном пути.
    """
    reply = await telegram_service.handle(seeded_db, valkey, _update("/link ABCDEFGH"))
    assert "не найден" in reply.text


async def test_chat_cannot_be_relinked_to_another_account(
    seeded_db: AsyncSession, valkey: FakeAsyncValkey
) -> None:
    """Уже привязанный чат к другой записи молча не переставляется.

    Иначе следующее уведомление ушло бы не тому человеку.
    """
    await _link_chat(seeded_db, valkey, ChannelKind.TELEGRAM, str(CHAT_ID))

    other = await users_repo.get_by_email(seeded_db, "other@example.com")
    assert other is not None
    code, _ = await channels_service.issue_code(valkey, other.id)

    reply = await telegram_service.handle(seeded_db, valkey, _update(f"/link {code}"))
    assert "уже привязан" in reply.text


async def test_linked_chats_visible_to_owner(
    client: AsyncClient,
    seeded_db: AsyncSession,
    valkey: FakeAsyncValkey,
    as_user: dict[str, str],
) -> None:
    """Пользователь видит свои привязки и может их снять."""
    await _link_chat(seeded_db, valkey, ChannelKind.TELEGRAM, str(CHAT_ID))

    listed = await client.get("/api/v1/auth/channels", headers=as_user)
    assert [item["channel"] for item in listed.json()] == ["telegram"]

    removed = await client.delete("/api/v1/auth/channels/telegram", headers=as_user)
    assert removed.status_code == 204
    assert (await client.get("/api/v1/auth/channels", headers=as_user)).json() == []


# --- Telegram: команды ---------------------------------------------------------------- #


async def test_unlinked_chat_gets_instructions(
    seeded_db: AsyncSession, valkey: FakeAsyncValkey
) -> None:
    """Непривязанный чат получает объяснение, а не молчание."""
    reply = await telegram_service.handle(seeded_db, valkey, _update("/new всё сломалось"))
    assert "не привязан" in reply.text
    assert await _tickets(seeded_db) == []


async def test_ticket_created_from_chat(seeded_db: AsyncSession, valkey: FakeAsyncValkey) -> None:
    """Привязанный чат заводит заявку."""
    user = await _link_chat(seeded_db, valkey, ChannelKind.TELEGRAM, str(CHAT_ID))

    reply = await telegram_service.handle(
        seeded_db, valkey, _update("/new Не открывается почта на ноутбуке")
    )

    tickets = await _tickets(seeded_db)
    assert len(tickets) == 1
    assert tickets[0].source == "telegram"
    assert tickets[0].requester_id == user.id
    assert f"#{tickets[0].id}" in reply.text


async def test_bot_name_in_command_ignored(
    seeded_db: AsyncSession, valkey: FakeAsyncValkey
) -> None:
    """Имя бота в команде отсекается.

    Telegram добавляет его в групповых чатах, где ботов может быть несколько.
    """
    await _link_chat(seeded_db, valkey, ChannelKind.TELEGRAM, str(CHAT_ID))

    await telegram_service.handle(seeded_db, valkey, _update("/new@helpdesk_bot Сломался сканер"))
    assert len(await _tickets(seeded_db)) == 1


async def test_empty_description_asks_for_text(
    seeded_db: AsyncSession, valkey: FakeAsyncValkey
) -> None:
    """Команда без текста не заводит пустую заявку."""
    await _link_chat(seeded_db, valkey, ChannelKind.TELEGRAM, str(CHAT_ID))

    reply = await telegram_service.handle(seeded_db, valkey, _update("/new"))
    assert "Опишите" in reply.text
    assert await _tickets(seeded_db) == []


async def test_status_shows_own_ticket(seeded_db: AsyncSession, valkey: FakeAsyncValkey) -> None:
    """Состояние своей заявки показывается."""
    user = await _link_chat(seeded_db, valkey, ChannelKind.TELEGRAM, str(CHAT_ID))
    ticket = await factories.create_ticket(seeded_db, requester_id=user.id, subject="Мониторы")
    await seeded_db.commit()

    reply = await telegram_service.handle(seeded_db, valkey, _update(f"/status {ticket.id}"))
    assert "Мониторы" in reply.text


async def test_status_of_foreign_ticket_refused(
    seeded_db: AsyncSession, valkey: FakeAsyncValkey
) -> None:
    """Чужая заявка через бота не показывается.

    Правила видимости те же, что и в API: канал не должен становиться обходным
    путём к чужой переписке.
    """
    await _link_chat(seeded_db, valkey, ChannelKind.TELEGRAM, str(CHAT_ID))
    other = await users_repo.get_by_email(seeded_db, "other@example.com")
    assert other is not None
    foreign = await factories.create_ticket(seeded_db, requester_id=other.id)
    await seeded_db.commit()

    reply = await telegram_service.handle(seeded_db, valkey, _update(f"/status {foreign.id}"))
    assert "не найдена" in reply.text


@pytest.mark.parametrize("text", ["/start", "/help", "/неизвестная"])
async def test_help_shown_for_service_commands(
    seeded_db: AsyncSession, valkey: FakeAsyncValkey, text: str
) -> None:
    """Справка показывается на служебные и незнакомые команды."""
    await _link_chat(seeded_db, valkey, ChannelKind.TELEGRAM, str(CHAT_ID))

    reply = await telegram_service.handle(seeded_db, valkey, _update(text))
    assert "/new" in reply.text


# --- Mattermost: slash-команда ----------------------------------------------------------- #


async def test_command_with_wrong_token_rejected() -> None:
    """Чужой токен не проходит."""
    with pytest.raises(AuthenticationError):
        mattermost_service.verify(_command("new тест", token="не тот"))


async def test_command_rejected_when_not_configured(monkeypatch: pytest.MonkeyPatch) -> None:
    """Ненастроенная интеграция не принимает команды даже с токеном."""
    monkeypatch.setattr(settings, "MATTERMOST_COMMAND_TOKEN", None)
    with pytest.raises(AuthenticationError):
        mattermost_service.verify(_command("new тест"))


async def test_mattermost_creates_ticket(seeded_db: AsyncSession, valkey: FakeAsyncValkey) -> None:
    """Slash-команда заводит заявку от привязанного пользователя."""
    user = await _link_chat(seeded_db, valkey, ChannelKind.MATTERMOST, MM_USER)

    reply = await mattermost_service.handle(seeded_db, valkey, _command("new Не печатает принтер"))

    tickets = await _tickets(seeded_db)
    assert len(tickets) == 1
    assert tickets[0].source == "mattermost"
    assert tickets[0].requester_id == user.id
    assert f"#{tickets[0].id}" in reply


async def test_mattermost_unlinked_gets_instructions(
    seeded_db: AsyncSession, valkey: FakeAsyncValkey
) -> None:
    """Непривязанный пользователь получает объяснение."""
    reply = await mattermost_service.handle(seeded_db, valkey, _command("new тест"))
    assert "не привязана" in reply
    assert await _tickets(seeded_db) == []


async def test_mattermost_command_endpoint_accepts_form(
    client: AsyncClient, seeded_db: AsyncSession, valkey: FakeAsyncValkey
) -> None:
    """Эндпоинт принимает форму, как её шлёт Mattermost."""
    await _link_chat(seeded_db, valkey, ChannelKind.MATTERMOST, MM_USER)

    response = await client.post(
        "/api/v1/integrations/mattermost/command",
        data={
            "token": MM_TOKEN,
            "user_id": MM_USER,
            "user_name": "ivanov",
            "text": "new Не работает вайфай",
        },
    )

    assert response.status_code == 200
    # Ответ виден только вызвавшему: сообщение бота в общем канале — шум.
    assert response.json()["response_type"] == "ephemeral"
    assert len(await _tickets(seeded_db)) == 1


@pytest.mark.parametrize("token", ["counterfeit", "подделка", ""])
async def test_mattermost_endpoint_rejects_wrong_token(client: AsyncClient, token: str) -> None:
    """Эндпоинт проверяет токен до разбора команды.

    Кириллица в токене даёт тот же отказ, что и латиница: сравнение идёт по
    байтам, иначе подобранное значение вызывало бы ошибку сервера.
    """
    response = await client.post(
        "/api/v1/integrations/mattermost/command",
        data={"token": token, "user_id": MM_USER, "text": "new тест"},
    )
    assert response.status_code == 401


async def test_oversized_command_body_rejected(client: AsyncClient) -> None:
    """Непомерное тело команды отвергается без разбора.

    Тело читается в память целиком, и без предела приёмник открыт для её
    исчерпания одним запросом.
    """
    response = await client.post(
        "/api/v1/integrations/mattermost/command",
        data={"token": MM_TOKEN, "user_id": MM_USER, "text": "new " + "a" * 70_000},
    )
    assert response.status_code == 422
