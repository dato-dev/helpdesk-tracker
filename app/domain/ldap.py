"""Правила работы с каталогом LDAP.

Модуль ограничен стандартной библиотекой. Здесь собрано то, что легко исполнить
неверно и трудно заметить: экранирование поискового фильтра, разбор членства в
группах и признак отключённой учётной записи.

**Про экранирование.** Значение, введённое пользователем, подставляется в
поисковый фильтр. Без экранирования строка ``*`` превращает фильтр
``(uid=*)`` в «любой пользователь», а ``ivanov)(uid=admin`` — в совершенно
другой запрос. Это инъекция LDAP, и защита от неё — RFC 4515 §3.
"""

from __future__ import annotations

from enum import StrEnum
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

# RFC 4515 §3: символы, которые обязаны быть представлены escape-последовательностью.
# Обратный слэш идёт первым — иначе он экранировал бы уже подставленные
# последовательности и превращал `*` в `\5c2a` вместо `\2a`.
_FILTER_ESCAPES = (
    ("\\", "\\5c"),
    ("*", "\\2a"),
    ("(", "\\28"),
    (")", "\\29"),
    ("\0", "\\00"),
)

# RFC 4514 §2.4: символы, экранируемые в значении относительного имени.
_DN_ESCAPES = (
    ("\\", "\\\\"),
    ('"', '\\"'),
    ("+", "\\+"),
    (",", "\\,"),
    (";", r"\;"),
    ("<", "\\<"),
    (">", "\\>"),
    ("=", "\\="),
    ("\0", "\\00"),
)

# Бит ACCOUNTDISABLE в атрибуте userAccountControl Active Directory
# (MS-ADTS 2.2.16). Собственного признака отключения в LDAP нет, поэтому для AD
# проверяется он, а для остальных каталогов — присутствие в выборке.
AD_ACCOUNT_DISABLED_FLAG = 0x2


class TlsMode(StrEnum):
    """Способ защиты соединения с каталогом.

    Незащищённого варианта здесь нет намеренно: пароль пользователя уходит в
    каталог в открытом виде при простом bind, и перехват сети даёт его целиком.
    Послабление для локального стенда задаётся отдельной настройкой приложения,
    а не значением этого перечисления.
    """

    LDAPS = "ldaps"
    STARTTLS = "starttls"


def escape_filter(value: str) -> str:
    """Экранировать значение для подстановки в поисковый фильтр (RFC 4515 §3).

    Применять обязательно ко всему, что пришло снаружи: к логину, к адресу
    почты, к имени группы. Пропуск ровно одного места достаточен для инъекции.
    """
    for character, replacement in _FILTER_ESCAPES:
        value = value.replace(character, replacement)
    return value


def escape_dn(value: str) -> str:
    """Экранировать значение внутри относительного имени (RFC 4514 §2.4).

    Отдельная функция: правила экранирования у имени и у фильтра разные, и
    подстановка одного вместо другого даёт либо ошибку разбора, либо обращение
    не к тому объекту.
    """
    escaped = value
    for character, replacement in _DN_ESCAPES:
        escaped = escaped.replace(character, replacement)
    # Пробел в начале и в конце, а также решётка в начале требуют экранирования
    # позиционно: внутри значения они допустимы.
    if escaped.startswith(("#", " ")):
        escaped = "\\" + escaped
    if escaped.endswith(" ") and not escaped.endswith("\\ "):
        escaped = escaped[:-1] + "\\ "
    return escaped


def build_user_filter(template: str, login: str) -> str:
    """Собрать фильтр поиска пользователя.

    Шаблон задаётся администратором и содержит ``{login}`` — например
    ``(&(objectClass=person)(|(uid={login})(mail={login})))``. Значение
    подставляется экранированным; сам шаблон приходит из настроек, то есть от
    администратора, а не от того, кто входит.
    """
    if "{login}" not in template:
        raise ValueError("В шаблоне фильтра нет подстановки {login}")
    return template.format(login=escape_filter(login))


def group_name(value: str) -> str:
    """Извлечь имя группы из значения атрибута членства.

    Каталоги отдают членство по-разному: OpenLDAP с ``memberOf`` — полным
    именем ``cn=helpdesk-agents,ou=groups,dc=example,dc=com``, а часть
    настроек — простым именем. Правила сопоставления с ролями администратор
    пишет по простому имени: полные имена в конфигурации нечитаемы и ломаются
    при переносе подразделения.
    """
    head = value.split(",", 1)[0].strip()
    attribute, separator, name = head.partition("=")
    if separator and attribute.strip().lower() in {"cn", "ou", "o"}:
        return name.strip()
    return head


def group_names(values: Iterable[str]) -> list[str]:
    """Превратить значения атрибута членства в имена групп."""
    return [name for name in (group_name(value) for value in values) if name]


def is_account_disabled(attributes: Mapping[str, object]) -> bool:
    """Проверить, отключена ли учётная запись в каталоге.

    Универсального признака в LDAP нет. Active Directory хранит его битом в
    ``userAccountControl``; OpenLDAP — не хранит вовсе, и там отключённые
    записи отсеиваются поисковым фильтром либо перестают попадать в выборку,
    что обнаруживает синхронизация.
    """
    raw = attributes.get("userAccountControl")
    if raw is None:
        return False
    try:
        return bool(int(str(raw)) & AD_ACCOUNT_DISABLED_FLAG)
    except (TypeError, ValueError):
        # Нечитаемое значение не повод закрыть человеку доступ: в худшем случае
        # отключённая запись войдёт один раз и будет отсеяна синхронизацией.
        return False


def first_value(attributes: Mapping[str, object], name: str) -> str | None:
    """Взять первое значение атрибута.

    LDAP многозначен по своей природе: ``mail`` может содержать несколько
    адресов, и клиент возвращает то список, то строку в зависимости от схемы.
    """
    value = attributes.get(name)
    if value is None:
        return None
    if isinstance(value, (list, tuple)):
        value = value[0] if value else None
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def all_values(attributes: Mapping[str, object], name: str) -> list[str]:
    """Взять все значения атрибута."""
    value = attributes.get(name)
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return [str(item).strip() for item in value if str(item).strip()]
    text = str(value).strip()
    return [text] if text else []
