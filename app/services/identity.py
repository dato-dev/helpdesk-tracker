"""Сопоставление личности из внешнего каталога с учётной записью системы.

Три сценария входа, и различать их обязательно:

* **связь уже есть** — вход по ``sub``, самый частый случай;
* **связи нет, но есть учётная запись с тем же адресом** — связывание, и оно же
  главный источник опасности: провайдер, не проверяющий почту, позволил бы
  захватить чужую запись, просто назвавшись её адресом;
* **ни связи, ни записи** — заведение при первом входе (JIT-provisioning).

Роли пересчитываются на каждом входе: каталог — источник истины о том, кто
сотрудник поддержки. Но трогаются только роли, которыми распоряжается
сопоставление, — см. ``domain.identity.managed_roles``.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from loguru import logger

from app.core.clock import utcnow
from app.core.errors import AuthenticationError
from app.db.models import ExternalIdentity, User, UserRole
from app.domain.identity import email_domain_allowed, managed_roles, map_roles, normalize_email
from app.repositories import identity as repo
from app.repositories import users as users_repo

if TYPE_CHECKING:
    from collections.abc import Mapping

    from sqlalchemy.ext.asyncio import AsyncSession

    from app.db.models import IdentityProvider

# Claim'ы, из которых берётся отображаемое имя, в порядке предпочтения.
_NAME_CLAIMS = ("name", "preferred_username", "given_name")


def display_name(claims: Mapping[str, Any], email: str) -> str:
    """Собрать отображаемое имя из claim'ов токена.

    Локальная часть адреса — последнее средство: показывать «i.ivanov» хуже, чем
    «Иван Иванов», но лучше, чем пустое поле в карточке заявки.
    """
    for claim in _NAME_CLAIMS:
        value = claims.get(claim)
        if isinstance(value, str) and value.strip():
            return value.strip()[:255]
    return email.partition("@")[0][:255]


def extract_groups(claims: Mapping[str, Any], group_claim: str) -> list[str]:
    """Достать список групп пользователя из токена.

    Провайдеры расходятся в форме: Authentik и Keycloak отдают массив строк,
    часть провайдеров — строку с разделителями. Обе формы принимаются, потому
    что чинить это настройкой провайдера долго, а результат один.
    """
    value = claims.get(group_claim)
    if isinstance(value, str):
        return [item.strip() for item in value.split(",") if item.strip()]
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    return []


def _role_rules(provider: IdentityProvider) -> dict[str, str]:
    """Разобрать правила сопоставления групп с ролями.

    Испорченный JSON не должен превращать вход в отказ: правила задаёт
    администратор, а расплачивался бы за опечатку каждый сотрудник. Вход
    проходит, роли не назначаются, в журнале остаётся предупреждение.
    """
    try:
        parsed = json.loads(provider.role_rules or "{}")
    except json.JSONDecodeError:
        logger.warning("Провайдер {code}: правила ролей нечитаемы", code=provider.code)
        return {}
    if not isinstance(parsed, dict):
        logger.warning("Провайдер {code}: правила ролей не являются объектом", code=provider.code)
        return {}
    return {str(key): str(value) for key, value in parsed.items()}


def _allowed_domains(provider: IdentityProvider) -> list[str]:
    """Список разрешённых почтовых доменов провайдера."""
    return (provider.email_domains or "").split(",")


async def _check_admission(provider: IdentityProvider, email: str) -> None:
    """Проверить, что обладателю адреса вообще разрешён вход."""
    if not email_domain_allowed(email, _allowed_domains(provider)):
        logger.warning("Провайдер {code}: домен адреса не разрешён", code=provider.code)
        raise AuthenticationError("Домен вашего адреса не разрешён для входа в систему")


async def _link_existing(
    db: AsyncSession, provider: IdentityProvider, user: User, subject: str, email: str
) -> ExternalIdentity:
    """Связать существующую учётную запись с личностью в каталоге."""
    existing = await repo.list_for_user(db, user.id)
    conflicting = next(
        (item for item in existing if item.provider_id == provider.id and item.subject != subject),
        None,
    )
    if conflicting is not None:
        # У записи уже есть другая личность у того же провайдера. Это либо
        # ошибка настройки, либо попытка присвоить чужую запись, и молча
        # добавлять вторую связь нельзя.
        logger.warning(
            "Учётная запись {user_id} уже связана с другой личностью провайдера {code}",
            user_id=str(user.id),
            code=provider.code,
        )
        raise AuthenticationError("Учётная запись уже связана с другой личностью в каталоге")

    identity = ExternalIdentity(
        provider_id=provider.id, user_id=user.id, subject=subject, email=email
    )
    db.add(identity)
    logger.info(
        "Учётная запись {user_id} связана с провайдером {code}",
        user_id=str(user.id),
        code=provider.code,
    )
    return identity


async def _provision(
    db: AsyncSession, provider: IdentityProvider, claims: Mapping[str, Any], email: str
) -> User:
    """Завести учётную запись при первом входе.

    ``password_hash`` остаётся пустым: локального пароля у такой записи нет.
    Пустая строка или случайный хэш выглядели бы как «пароль есть, но никто его
    не знает» — и восстановление пароля стало бы обходом каталога.
    """
    user = User(
        email=email,
        full_name=display_name(claims, email),
        password_hash=None,
    )
    db.add(user)
    await db.flush()
    logger.info(
        "Провайдер {code}: заведена учётная запись {user_id}",
        code=provider.code,
        user_id=str(user.id),
    )
    return user


async def sync_roles(
    db: AsyncSession, provider: IdentityProvider, user: User, groups: list[str]
) -> None:
    """Привести роли пользователя в соответствие его группам в каталоге.

    Снимаются только роли, упомянутые в правилах: роль, выданную вручную и
    сопоставлением не управляемую, вход через каталог не тронет. Иначе первый же
    вход администратора через SSO лишил бы его прав, выданных до подключения
    провайдера.
    """
    rules = _role_rules(provider)
    desired = map_roles(groups, rules, provider.default_role)
    managed = managed_roles(rules, provider.default_role)
    current = await users_repo.role_names(db, user.id)

    granted = sorted(desired - current)
    revoked = sorted((current & managed) - desired)

    for name in granted:
        role = await users_repo.get_role_by_name(db, name)
        if role is None:
            logger.warning(
                "Провайдер {code}: роль {role} не существует", code=provider.code, role=name
            )
            continue
        db.add(UserRole(user_id=user.id, role_id=role.id))

    for name in revoked:
        role = await users_repo.get_role_by_name(db, name)
        link = await users_repo.get_user_role(db, user.id, role.id) if role else None
        if link is not None:
            await db.delete(link)

    if granted or revoked:
        logger.info(
            "Провайдер {code}: роли пользователя {user_id} — выдано [{granted}], снято [{revoked}]",
            code=provider.code,
            user_id=str(user.id),
            granted=",".join(granted),
            revoked=",".join(revoked),
        )


async def resolve_user(
    db: AsyncSession, provider: IdentityProvider, claims: Mapping[str, Any]
) -> User:
    """Определить учётную запись по содержимому ``id_token``.

    Возвращает пользователя, готового к выдаче токенов. Все отказы — исключения
    аутентификации: снаружи это неудачный вход, а не ошибка сервера.
    """
    subject = str(claims.get("sub", "")).strip()
    if not subject:
        raise AuthenticationError("Провайдер не сообщил идентификатор пользователя")

    raw_email = claims.get("email")
    if not isinstance(raw_email, str) or "@" not in raw_email:
        # Без адреса нельзя ни связать запись, ни завести её, ни отправить
        # уведомление. Проще сказать об этом, чем создавать запись-призрак.
        raise AuthenticationError("Провайдер не сообщил адрес электронной почты")

    email = normalize_email(raw_email)
    await _check_admission(provider, email)

    identity = await repo.get_identity(db, provider.id, subject)
    if identity is not None:
        user = identity.user
        identity.email = email
        identity.last_login_at = utcnow()
    else:
        user = await _bind(db, provider, claims, subject, email)

    if not user.is_active:
        # Учётную запись отключили в системе — каталог этого не отменяет.
        raise AuthenticationError("Учётная запись отключена")

    if provider.sync_roles:
        await sync_roles(db, provider, user, extract_groups(claims, provider.group_claim))

    await db.commit()
    return user


async def _bind(
    db: AsyncSession,
    provider: IdentityProvider,
    claims: Mapping[str, Any],
    subject: str,
    email: str,
) -> User:
    """Связать личность с существующей записью либо завести новую."""
    existing = await users_repo.get_by_email(db, email)

    if existing is not None:
        # Связывание по адресу — приём чужой личности за свою, если провайдер не
        # подтвердил владение адресом. `email_verified` для этого и существует.
        if not provider.allow_link_by_email or claims.get("email_verified") is not True:
            logger.warning("Провайдер {code}: связывание по адресу отклонено", code=provider.code)
            raise AuthenticationError(
                "Учётная запись с таким адресом уже существует; обратитесь к администратору"
            )
        await _link_existing(db, provider, existing, subject, email)
        await db.flush()
        return existing

    if not provider.allow_jit:
        raise AuthenticationError("Учётная запись не заведена; обратитесь к администратору")

    user = await _provision(db, provider, claims, email)
    db.add(
        ExternalIdentity(
            provider_id=provider.id,
            user_id=user.id,
            subject=subject,
            email=email,
            last_login_at=utcnow(),
        )
    )
    await db.flush()
    return user
