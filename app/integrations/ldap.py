"""Клиент каталога LDAP и Active Directory.

Используется ``ldap3`` — реализация на чистом Python: нативной сборки в образе
не появляется, а значит, не появляется и слоя C-библиотек в SBOM. Клиент
синхронный, поэтому обращения уходят в отдельный поток, как и отправка почты:
держать событийный цикл занятым на время сетевого обмена с контроллером домена
нельзя.

**Шифрование обязательно.** Простой bind передаёт пароль пользователя в каталог
открытым текстом — это устройство протокола, а не недоработка. Поэтому режима
без TLS здесь нет вовсе: только LDAPS или StartTLS, и неудачный StartTLS
прекращает попытку, а не продолжает её по открытому каналу.
"""

from __future__ import annotations

import asyncio
import queue
import ssl
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import ldap3
from ldap3.core.exceptions import LDAPException
from loguru import logger

from app.domain.ldap import (
    TlsMode,
    all_values,
    build_user_filter,
    escape_filter,
    first_value,
    group_names,
    is_account_disabled,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

    from app.db.models import LdapDirectory

# Атрибут признака отключения в Active Directory. Запрашивается всегда: в
# каталогах, где его нет, сервер просто не вернёт его, и это не ошибка.
_AD_STATE_ATTRIBUTE = "userAccountControl"

# Сколько служебных соединений держать открытыми. Установка соединения с
# контроллером домена — это TCP, TLS-рукопожатие и bind; на каждый вход это
# втрое дороже самого поиска.
_POOL_SIZE = 4

# Сколько раз повторять поиск при обрыве соединения. Второй попытки достаточно:
# она идёт по заведомо свежему соединению, и её отказ означает недоступность
# каталога, а не устаревшую сессию.
_SEARCH_ATTEMPTS = 2


class LdapError(Exception):
    """Каталог недоступен, настроен неверно или ответил неожиданно."""


class LdapAuthError(LdapError):
    """Каталог отверг учётные данные."""


@dataclass(frozen=True, slots=True)
class DirectoryUser:
    """Запись пользователя, как её видит каталог."""

    subject: str
    dn: str
    email: str | None
    full_name: str | None
    groups: tuple[str, ...]
    disabled: bool


class LdapClient:
    """Обращения к одному каталогу.

    Держит пул служебных соединений для поиска. Проверка пароля выполняется
    отдельным короткоживущим соединением: повторно связывать общее соединение
    от имени очередного пользователя нельзя — параллельный поиск ушёл бы с
    чужими правами.
    """

    def __init__(self, directory: LdapDirectory, *, allow_insecure: bool = False) -> None:
        self._directory = directory
        self._allow_insecure = allow_insecure
        self._server = self._build_server()
        self._idle: queue.LifoQueue[ldap3.Connection] = queue.LifoQueue(maxsize=_POOL_SIZE)

    # --- Соединение ---------------------------------------------------------- #

    def _build_server(self) -> ldap3.Server:
        """Собрать описание сервера с обязательным шифрованием."""
        directory = self._directory
        parts = urlsplit(directory.server_uri)
        scheme = parts.scheme.lower()

        if scheme not in {"ldap", "ldaps"}:
            raise LdapError(f"Схема '{parts.scheme}' не поддерживается")
        if not parts.hostname:
            raise LdapError("В адресе каталога не указан узел")

        use_ssl = directory.tls_mode is TlsMode.LDAPS
        if use_ssl and scheme != "ldaps":
            raise LdapError("Режим LDAPS требует адреса ldaps://")
        if not use_ssl and scheme != "ldap":
            raise LdapError("Режим StartTLS требует адреса ldap://")

        if not directory.verify_certificate and not self._allow_insecure:
            # Без проверки сертификата шифрование защищает от пассивного
            # перехвата, но не от подмены сервера, — а серверу мы отдаём пароль
            # пользователя.
            raise LdapError("Проверка сертификата отключена, а LDAP_ALLOW_INSECURE не разрешён")

        validate = ssl.CERT_REQUIRED if directory.verify_certificate else ssl.CERT_NONE
        tls = ldap3.Tls(
            validate=validate,
            version=ssl.PROTOCOL_TLS_CLIENT,
            ca_certs_data=directory.ca_certificate or None,
        )
        return ldap3.Server(
            host=parts.hostname,
            port=parts.port or (636 if use_ssl else 389),
            use_ssl=use_ssl,
            tls=tls,
            connect_timeout=directory.connect_timeout_seconds,
            # Схему сервера не читаем: она весит сотни килобайт и на каждом
            # соединении запрашивалась бы заново, а нужных нам атрибутов там нет.
            get_info=ldap3.NONE,
        )

    def _open(self, user: str, password: str) -> ldap3.Connection:
        """Открыть соединение и связать его с указанной учётной записью."""
        connection = ldap3.Connection(
            self._server,
            user=user,
            password=password,
            raise_exceptions=False,
            auto_referrals=False,
        )
        try:
            self._establish(connection)
        except Exception:
            # Соединение остаётся открытым при любом отказе: без unbind сокет и
            # поток обслуживания живут до сборки мусора.
            connection.unbind()
            raise
        return connection

    def _establish(self, connection: ldap3.Connection) -> None:
        """Поднять шифрование и связать соединение с учётной записью."""
        self._negotiate_tls(connection)
        if not self._bind(connection):
            raise LdapAuthError(str(connection.result.get("description", "bind отклонён")))

    def _negotiate_tls(self, connection: ldap3.Connection) -> None:
        """Открыть канал и поднять шифрование."""
        try:
            connection.open()
            started = (
                connection.start_tls() if self._directory.tls_mode is TlsMode.STARTTLS else True
            )
        except LDAPException as exc:
            raise LdapError(f"Сбой соединения с каталогом: {type(exc).__name__}") from exc

        if not started:
            # Отступать на открытый канал нельзя: пароль ушёл бы в сеть как
            # есть. Отказ StartTLS — это конец попытки.
            raise LdapError("Каталог не согласился на StartTLS")

    @staticmethod
    def _bind(connection: ldap3.Connection) -> bool:
        """Выполнить привязку, отделив сбой сети от отказа в учётных данных."""
        try:
            return bool(connection.bind())
        except LDAPException as exc:
            raise LdapError(f"Сбой привязки к каталогу: {type(exc).__name__}") from exc

    def _service_connection(self) -> ldap3.Connection:
        """Соединение под служебной учётной записью."""
        try:
            return self._open(self._directory.bind_dn, self._directory.bind_password)
        except LdapAuthError as exc:
            # Отказ служебной записи — ошибка настройки, а не неудачный вход
            # пользователя, и путать их нельзя.
            raise LdapError(f"Служебная учётная запись отвергнута каталогом: {exc}") from exc

    @contextmanager
    def _borrow(self) -> Iterator[ldap3.Connection]:
        """Взять служебное соединение из пула и вернуть его обратно."""
        try:
            connection = self._idle.get_nowait()
        except queue.Empty:
            connection = self._service_connection()

        try:
            yield connection
        except Exception:
            # Соединение могло оборваться — в пул оно больше не годится.
            connection.unbind()
            raise
        else:
            try:
                self._idle.put_nowait(connection)
            except queue.Full:
                connection.unbind()

    def _search(self, **kwargs: Any) -> list[dict[str, Any]]:
        """Выполнить поиск, повторив один раз при обрыве соединения.

        Соединение из пула могло простоять дольше, чем каталог держит сессию.
        Отличить живое от закрытого заранее нельзя — дешевле попробовать и
        переоткрыть при отказе.
        """
        for attempt in range(1, _SEARCH_ATTEMPTS + 1):
            try:
                with self._borrow() as connection:
                    return self._run_search(connection, **kwargs)
            except LDAPException as exc:
                if attempt == _SEARCH_ATTEMPTS:
                    raise LdapError(f"Ошибка поиска в каталоге: {type(exc).__name__}") from exc
                logger.debug("Соединение с каталогом переоткрывается после сбоя")
        raise LdapError("Поиск в каталоге не выполнен")  # pragma: no cover — цикл всегда выходит

    @staticmethod
    def _run_search(
        connection: ldap3.Connection,
        *,
        base: str,
        search_filter: str,
        attributes: list[str],
        page_size: int,
    ) -> list[dict[str, Any]]:
        """Постраничный обход результата.

        Каталоги ограничивают размер выдачи: без постраничного обхода на тысяче
        записей вернётся первая сотня, и синхронизация молча деактивирует всех
        остальных.
        """
        found: list[dict[str, Any]] = []
        for item in connection.extend.standard.paged_search(
            search_base=base,
            search_filter=search_filter,
            search_scope=ldap3.SUBTREE,
            attributes=attributes,
            paged_size=page_size,
            generator=False,
        ):
            if item.get("type") != "searchResEntry":
                continue
            found.append({"dn": str(item["dn"]), "attributes": dict(item["attributes"])})
        return found

    # --- Разбор записей ------------------------------------------------------- #

    def _attributes(self) -> list[str]:
        """Набор запрашиваемых атрибутов."""
        directory = self._directory
        return [
            directory.uid_attribute,
            directory.email_attribute,
            directory.name_attribute,
            directory.group_attribute,
            _AD_STATE_ATTRIBUTE,
        ]

    def _resolve_groups(self, dn: str, attributes: dict[str, Any]) -> tuple[str, ...]:
        """Определить группы пользователя.

        Сначала по атрибуту членства. Если он пуст — обратным поиском по
        группам: в OpenLDAP ``memberOf`` даёт оверлей, который включён далеко не
        везде, и без запасного пути членство просто теряется.
        """
        direct = all_values(attributes, self._directory.group_attribute)
        if direct:
            return tuple(group_names(direct))

        base = self._directory.group_base_dn
        template = self._directory.group_filter
        if not base or not template or "{dn}" not in template:
            return ()

        entries = self._search(
            base=base,
            search_filter=template.format(dn=escape_filter(dn)),
            attributes=["cn"],
            page_size=self._directory.page_size,
        )
        return tuple(
            name for name in (first_value(entry["attributes"], "cn") for entry in entries) if name
        )

    def _to_user(self, entry: dict[str, Any]) -> DirectoryUser | None:
        """Превратить запись каталога в пользователя.

        ``None`` означает, что запись непригодна: без неизменного
        идентификатора связать её с учётной записью нельзя, а привязка по имени
        рассыпалась бы при первом же переводе человека в другое подразделение.
        """
        attributes = entry["attributes"]
        subject = first_value(attributes, self._directory.uid_attribute)
        if subject is None:
            logger.warning(
                "Запись каталога без атрибута {attr} пропущена",
                attr=self._directory.uid_attribute,
            )
            return None

        return DirectoryUser(
            subject=subject,
            dn=entry["dn"],
            email=first_value(attributes, self._directory.email_attribute),
            full_name=first_value(attributes, self._directory.name_attribute),
            groups=self._resolve_groups(entry["dn"], attributes),
            disabled=is_account_disabled(attributes),
        )

    # --- Операции ------------------------------------------------------------- #

    def _find_sync(self, login: str) -> DirectoryUser | None:
        """Найти пользователя по логину или адресу."""
        directory = self._directory
        try:
            search_filter = build_user_filter(directory.user_filter, login)
        except ValueError as exc:
            raise LdapError(str(exc)) from exc

        entries = self._search(
            base=directory.user_base_dn,
            search_filter=search_filter,
            attributes=self._attributes(),
            page_size=directory.page_size,
        )
        if not entries:
            return None
        if len(entries) > 1:
            # Неоднозначное совпадение — отказ. Выбрать «первую попавшуюся»
            # запись значило бы впустить не того человека.
            logger.warning("Каталог вернул несколько записей на один логин")
            raise LdapError("Логину соответствует несколько записей каталога")
        return self._to_user(entries[0])

    def _authenticate_sync(self, login: str, password: str) -> DirectoryUser:
        """Проверить пароль пользователя привязкой к каталогу."""
        if not password:
            # Пустой пароль в простом bind означает анонимную привязку, и
            # каталог отвечает на неё успехом. Проверка стоит здесь, а не
            # полагается на библиотеку: свойство это защитное, и читателю оно
            # должно быть видно.
            raise LdapAuthError("Пустой пароль")

        user = self._find_sync(login)
        if user is None:
            raise LdapAuthError("Пользователь не найден в каталоге")

        # Пароль проверяет каталог: сравнивать хэши самостоятельно означало бы
        # обойти его политику паролей, блокировки и журнал неудачных попыток.
        connection = self._open(user.dn, password)
        connection.unbind()

        if user.disabled:
            raise LdapAuthError("Учётная запись отключена в каталоге")
        return user

    def _list_sync(self) -> list[DirectoryUser]:
        """Прочитать всех пользователей каталога."""
        directory = self._directory
        entries = self._search(
            base=directory.user_base_dn,
            # Шаблон рассчитан на подстановку логина; для полной выборки
            # подставляется маска — единственное место, где она уместна.
            search_filter=directory.user_filter.replace("{login}", "*"),
            attributes=self._attributes(),
            page_size=directory.page_size,
        )
        return [user for user in (self._to_user(entry) for entry in entries) if user is not None]

    def _check_sync(self) -> dict[str, str]:
        """Проверить доступность каталога и права служебной записи."""
        entries = self._search(
            base=self._directory.user_base_dn,
            search_filter=self._directory.user_filter.replace("{login}", "*"),
            attributes=[self._directory.uid_attribute],
            page_size=1,
        )
        return {
            "server": self._directory.server_uri,
            "tls": str(self._directory.tls_mode),
            "base_dn": self._directory.user_base_dn,
            "users_found": str(len(entries)),
        }

    async def authenticate(self, login: str, password: str) -> DirectoryUser:
        """Проверить учётные данные пользователя."""
        return await asyncio.to_thread(self._authenticate_sync, login, password)

    async def find(self, login: str) -> DirectoryUser | None:
        """Найти пользователя, не проверяя пароль."""
        return await asyncio.to_thread(self._find_sync, login)

    async def list_users(self) -> list[DirectoryUser]:
        """Прочитать всех пользователей для синхронизации."""
        return await asyncio.to_thread(self._list_sync)

    async def check(self) -> dict[str, str]:
        """Проверить связь с каталогом."""
        return await asyncio.to_thread(self._check_sync)

    async def aclose(self) -> None:
        """Закрыть соединения пула."""
        await asyncio.to_thread(self._close_sync)

    def _close_sync(self) -> None:
        """Закрыть все свободные соединения."""
        while True:
            try:
                self._idle.get_nowait().unbind()
            except queue.Empty:
                return
