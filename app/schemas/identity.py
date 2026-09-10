"""Схемы внешних источников личности."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from pydantic import (
    AnyHttpUrl,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

from app.domain.identity import ProviderKind
from app.domain.ldap import TlsMode

ProviderCode = Annotated[
    str, StringConstraints(min_length=2, max_length=32, pattern=r"^[a-z0-9_-]+$")
]
ProviderName = Annotated[str, StringConstraints(min_length=2, max_length=100)]


class ProviderPublicOut(BaseModel):
    """Провайдер в том виде, в каком его видит экран входа.

    Ровно то, что нужно для кнопки «войти через ...». Ни издателя, ни
    идентификатора клиента: список отдаётся без аутентификации, и сообщать
    анониму строение внутренней инфраструктуры незачем.
    """

    model_config = ConfigDict(from_attributes=True)

    code: str
    name: str
    kind: ProviderKind


class OidcSettingsIn(BaseModel):
    """Параметры подключения к OIDC-провайдеру."""

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "issuer": "https://id.example.com/application/o/helpdesk/",
                    "client_id": "helpdesk",
                    # nosec B105 — подсказка в примере схемы, а не значение
                    "client_secret": "<секрет из настроек провайдера>",
                    "scopes": "openid profile email",
                }
            ]
        }
    )

    issuer: AnyHttpUrl = Field(description="Ожидаемое значение claim iss")
    discovery_url: AnyHttpUrl | None = Field(
        default=None, description="Документ конфигурации; по умолчанию собирается из issuer"
    )
    client_id: Annotated[str, StringConstraints(min_length=1, max_length=255)]
    # Секрет принимается, но никогда не возвращается: см. OidcSettingsOut.
    client_secret: Annotated[str, StringConstraints(min_length=1, max_length=512)]
    scopes: Annotated[str, StringConstraints(min_length=5, max_length=255)] = "openid profile email"


class LdapSettingsIn(BaseModel):
    """Параметры подключения к каталогу LDAP или Active Directory."""

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "server_uri": "ldaps://dc.example.com:636",
                    "tls_mode": "ldaps",
                    "bind_dn": "cn=helpdesk,ou=service,dc=example,dc=com",
                    # nosec B105 — подсказка в примере схемы, а не значение
                    "bind_password": "<пароль служебной записи>",
                    "user_base_dn": "ou=people,dc=example,dc=com",
                    "user_filter": "(&(objectClass=person)(|(uid={login})(mail={login})))",
                    "uid_attribute": "entryUUID",
                    "group_base_dn": "ou=groups,dc=example,dc=com",
                    "group_filter": "(&(objectClass=groupOfNames)(member={dn}))",
                }
            ]
        }
    )

    server_uri: Annotated[str, StringConstraints(min_length=8, max_length=512)] = Field(
        description="ldaps://узел:636 либо ldap://узел:389 при StartTLS"
    )
    tls_mode: TlsMode = Field(
        default=TlsMode.LDAPS,
        description=(
            "Режима без шифрования нет: простой bind передаёт пароль пользователя открытым текстом"
        ),
    )
    verify_certificate: bool = True
    ca_certificate: str | None = Field(
        default=None, description="Корневой сертификат в PEM для частного удостоверяющего центра"
    )
    connect_timeout_seconds: Annotated[int, Field(ge=1, le=120)] = 10

    bind_dn: Annotated[str, StringConstraints(min_length=1, max_length=512)] = Field(
        description="Служебная запись для поиска: анонимный поиск в AD запрещён"
    )
    bind_password: Annotated[str, StringConstraints(min_length=1, max_length=512)]

    user_base_dn: Annotated[str, StringConstraints(min_length=1, max_length=512)]
    user_filter: Annotated[str, StringConstraints(min_length=5, max_length=1024)] = Field(
        default="(&(objectClass=person)(|(uid={login})(mail={login})))",
        description="Шаблон с подстановкой {login}; значение экранируется по RFC 4515",
    )
    uid_attribute: Annotated[str, StringConstraints(min_length=1, max_length=64)] = Field(
        default="entryUUID",
        description="Неизменный идентификатор записи: entryUUID в OpenLDAP, objectGUID в AD",
    )
    email_attribute: Annotated[str, StringConstraints(min_length=1, max_length=64)] = "mail"
    name_attribute: Annotated[str, StringConstraints(min_length=1, max_length=64)] = "cn"

    group_attribute: Annotated[str, StringConstraints(min_length=1, max_length=64)] = "memberOf"
    group_base_dn: str | None = Field(
        default=None, description="Обратный поиск групп, если memberOf не заполняется"
    )
    group_filter: str | None = Field(
        default=None, description="Шаблон обратного поиска с подстановкой {dn}"
    )

    sync_enabled: bool = True
    page_size: Annotated[int, Field(ge=1, le=5000)] = 500

    @field_validator("user_filter")
    @classmethod
    def _check_login_placeholder(cls, value: str) -> str:
        """Без подстановки логина фильтр найдёт кого угодно, только не того, кто входит."""
        if "{login}" not in value:
            raise ValueError("В шаблоне фильтра нет подстановки {login}")
        return value

    @field_validator("group_filter")
    @classmethod
    def _check_dn_placeholder(cls, value: str | None) -> str | None:
        """Обратный поиск без подстановки имени вернул бы все группы разом."""
        if value is not None and "{dn}" not in value:
            raise ValueError("В шаблоне поиска групп нет подстановки {dn}")
        return value


class ProviderIn(BaseModel):
    """Настройки внешнего источника личности.

    Общая часть — правила выдачи ролей и заведения записей — одинакова для
    любого источника; параметры соединения различаются полностью, поэтому
    вложены отдельными блоками. Плоская схема потребовала бы три десятка
    необязательных полей, половина из которых всегда пуста, а какая именно —
    зависит от ``kind``.
    """

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "code": "authentik",
                    "name": "Вход через Authentik",
                    "kind": "oidc",
                    "role_rules": {"helpdesk-admins": "admin", "helpdesk-agents": "agent"},
                    "default_role": "user",
                    "email_domains": "example.com",
                    "oidc": {
                        "issuer": "https://id.example.com/application/o/helpdesk/",
                        "client_id": "helpdesk",
                        # nosec B105 — подсказка в примере схемы, а не значение
                        "client_secret": "<секрет>",
                    },
                }
            ]
        }
    )

    code: ProviderCode = Field(description="Код в адресе входа; латиница")
    name: ProviderName = Field(description="Подпись на кнопке входа")
    kind: ProviderKind = ProviderKind.OIDC
    is_active: bool = True

    group_claim: Annotated[str, StringConstraints(min_length=1, max_length=64)] = "groups"
    role_rules: dict[str, str] = Field(
        default_factory=dict, description="Соответствие «группа каталога → роль системы»"
    )
    default_role: Annotated[str, StringConstraints(max_length=16)] | None = "user"
    sync_roles: bool = True

    allow_jit: bool = Field(default=True, description="Заводить запись при первом входе")
    allow_link_by_email: bool = Field(
        default=True,
        description=(
            "Связывать с существующей записью по адресу. Для OIDC выполняется только при "
            "email_verified в токене: иначе провайдер без проверки почты позволил бы "
            "присвоить чужую учётную запись"
        ),
    )
    email_domains: str | None = Field(
        default=None, description="Разрешённые домены адресов через запятую; пусто — все"
    )

    oidc: OidcSettingsIn | None = None
    ldap: LdapSettingsIn | None = None

    @model_validator(mode="after")
    def _check_settings_match_kind(self) -> ProviderIn:
        """Блок настроек обязан соответствовать типу источника.

        Проверка нужна здесь, а не в сервисе: провайдер без параметров
        соединения сохранился бы успешно и сломался при первом входе — то есть у
        живого пользователя, а не у администратора.
        """
        expected = {ProviderKind.OIDC: self.oidc, ProviderKind.LDAP: self.ldap}
        if self.kind not in expected:
            raise ValueError(f"Тип источника '{self.kind}' пока не поддерживается")
        if expected[self.kind] is None:
            raise ValueError(f"Для типа '{self.kind}' не заданы параметры подключения")

        extra = [
            name
            for kind, name in ((ProviderKind.OIDC, "oidc"), (ProviderKind.LDAP, "ldap"))
            if kind is not self.kind and getattr(self, name) is not None
        ]
        if extra:
            raise ValueError(f"Лишние параметры для типа '{self.kind}': {', '.join(extra)}")
        return self


class ProviderUpdate(BaseModel):
    """Изменяемые настройки провайдера.

    Секреты здесь тоже принимаются: сменить их нужно уметь, а вот прочитать — нет.
    """

    name: ProviderName | None = None
    is_active: bool | None = None
    group_claim: Annotated[str, StringConstraints(min_length=1, max_length=64)] | None = None
    role_rules: dict[str, str] | None = None
    default_role: Annotated[str, StringConstraints(max_length=16)] | None = None
    sync_roles: bool | None = None
    allow_jit: bool | None = None
    allow_link_by_email: bool | None = None
    email_domains: str | None = None

    oidc: OidcSettingsIn | None = None
    ldap: LdapSettingsIn | None = None


class OidcSettingsOut(BaseModel):
    """Параметры OIDC-провайдера без секрета."""

    issuer: str
    discovery_url: str | None
    client_id: str
    scopes: str


class LdapSettingsOut(BaseModel):
    """Параметры каталога без пароля служебной записи."""

    server_uri: str
    tls_mode: TlsMode
    verify_certificate: bool
    connect_timeout_seconds: int
    bind_dn: str
    user_base_dn: str
    user_filter: str
    uid_attribute: str
    email_attribute: str
    name_attribute: str
    group_attribute: str
    group_base_dn: str | None
    group_filter: str | None
    sync_enabled: bool
    page_size: int
    last_sync_at: datetime | None


class ProviderOut(BaseModel):
    """Провайдер в админ-панели.

    Секретов здесь нет и не появится: обмен кода и привязка к каталогу требуют
    самих секретов, а не их хэшей, поэтому в базе они лежат открытыми — тем
    важнее, чтобы наружу они не уходили ни разу. Забытый секрет заменяется новым.
    """

    id: int
    code: str
    name: str
    kind: ProviderKind
    is_active: bool
    group_claim: str
    role_rules: dict[str, str]
    default_role: str | None
    sync_roles: bool
    allow_jit: bool
    allow_link_by_email: bool
    email_domains: str | None
    linked_accounts: int = Field(description="Сколько учётных записей связано с провайдером")
    created_at: datetime
    updated_at: datetime

    oidc: OidcSettingsOut | None = None
    ldap: LdapSettingsOut | None = None


class SyncReportOut(BaseModel):
    """Итог обхода каталога."""

    provider_code: str
    seen: int = Field(description="Сколько записей вернул каталог")
    linked: int = Field(description="У скольких связанных записей обновлены роли")
    deactivated: int = Field(description="Сколько записей отключено: исчезли из каталога")
    failed: str | None = Field(default=None, description="Причина, если обход не выполнен")


class AuthorizeOut(BaseModel):
    """Куда отправить пользователя, чтобы он представился провайдеру."""

    authorization_url: str = Field(description="Полный адрес перехода к провайдеру")
    state: str = Field(description="Значение, связывающее ответ провайдера с этой попыткой входа")


class CallbackIn(BaseModel):
    """Код авторизации, полученный от провайдера.

    Провайдер возвращается не сюда, а на адрес фронтенда: код в адресной строке
    попадает в журнал прокси и в историю браузера, поэтому фронтенд немедленно
    пересылает его сюда телом запроса и очищает адрес.
    """

    code: Annotated[str, StringConstraints(min_length=1, max_length=4096)]
    state: Annotated[str, StringConstraints(min_length=1, max_length=512)]


class ExternalIdentityOut(BaseModel):
    """Связь учётной записи с личностью во внешнем каталоге."""

    provider_code: str
    provider_name: str
    subject: str
    email: str | None
    created_at: datetime
    last_login_at: datetime | None


class LogoutOut(BaseModel):
    """Результат выхода.

    ``end_session_url`` заполняется, если сессия открыта через провайдера: чтобы
    выход состоялся, у него нужно закрыть сессию тоже. Иначе нажатие «Войти»
    немедленно вернёт пользователя обратно без единого вопроса.
    """

    end_session_url: str | None = None
