"""Правила работы с каталогом LDAP.

Главное здесь — экранирование поискового фильтра. Значение, введённое тем, кто
входит, подставляется в фильтр; без экранирования ``*`` превращает
``(uid=*)`` в «любой пользователь», а ``ivanov)(uid=admin`` — в совершенно
другой запрос.
"""

from __future__ import annotations

import pytest

from app.domain.ldap import (
    AD_ACCOUNT_DISABLED_FLAG,
    TlsMode,
    all_values,
    build_user_filter,
    escape_dn,
    escape_filter,
    first_value,
    group_name,
    group_names,
    is_account_disabled,
)

TEMPLATE = "(&(objectClass=person)(|(uid={login})(mail={login})))"


# --- Экранирование фильтра (RFC 4515 §3) -------------------------------------- #


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("*", r"\2a"),
        ("(", r"\28"),
        (")", r"\29"),
        ("\\", r"\5c"),
        ("\0", r"\00"),
    ],
)
def test_special_characters_escaped(raw: str, expected: str) -> None:
    """Каждый специальный символ заменяется своей последовательностью."""
    assert escape_filter(raw) == expected


def test_backslash_escaped_before_others() -> None:
    """Обратный слэш обрабатывается первым.

    Иначе он экранировал бы уже подставленные последовательности, и ``*``
    превращалась бы в ``\\5c2a`` вместо ``\\2a`` — то есть в другой символ.
    """
    assert escape_filter("\\*") == r"\5c\2a"


def test_wildcard_cannot_widen_search() -> None:
    """Маска не проходит в фильтр.

    Без экранирования вход по логину ``*`` находил бы первого попавшегося
    пользователя каталога.
    """
    assert "*" not in build_user_filter(TEMPLATE, "*")


def test_injection_cannot_change_filter_structure() -> None:
    """Попытка дописать своё условие остаётся текстом.

    Классическая инъекция LDAP: ``x)(uid=admin`` закрывает наше условие и
    открывает своё.
    """
    result = build_user_filter(TEMPLATE, "x)(uid=admin")
    assert result.count("(") == TEMPLATE.count("(")
    assert result.count(")") == TEMPLATE.count(")")
    assert r"\29\28" in result


def test_ordinary_login_unchanged() -> None:
    """Обычный логин экранирование не портит."""
    assert build_user_filter(TEMPLATE, "ivanov@example.com").count("ivanov@example.com") == 2


def test_template_without_placeholder_rejected() -> None:
    """Шаблон без подстановки логина — ошибка настройки, а не поиск по всем."""
    with pytest.raises(ValueError, match=r"\{login\}"):
        build_user_filter("(objectClass=person)", "ivanov")


# --- Экранирование имени (RFC 4514 §2.4) --------------------------------------- #


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Иванов, Иван", r"Иванов\, Иван"),
        ("a+b", r"a\+b"),
        ('кавычка"', r"кавычка\""),
        ("равно=", r"равно\="),
    ],
)
def test_dn_special_characters_escaped(raw: str, expected: str) -> None:
    """Символы, разделяющие части имени, экранируются."""
    assert escape_dn(raw) == expected


def test_dn_leading_and_trailing_space_escaped() -> None:
    """Пробел по краям значим позиционно и требует экранирования."""
    assert escape_dn(" Иван").startswith("\\")
    assert escape_dn("Иван ").endswith("\\ ")


def test_dn_leading_hash_escaped() -> None:
    """Решётка в начале означала бы шестнадцатеричную запись значения."""
    assert escape_dn("#value").startswith("\\#")


# --- Группы ------------------------------------------------------------------- #


def test_group_extracted_from_distinguished_name() -> None:
    """Из полного имени берётся первая часть.

    Правила сопоставления администратор пишет по простому имени: полные имена
    нечитаемы и ломаются при переносе подразделения.
    """
    assert group_name("cn=helpdesk-agents,ou=groups,dc=example,dc=com") == "helpdesk-agents"


def test_plain_group_name_passes_through() -> None:
    """Каталог, отдающий простое имя, обрабатывается так же."""
    assert group_name("helpdesk-agents") == "helpdesk-agents"


def test_unknown_attribute_kept_as_is() -> None:
    """Незнакомый вид первой части не отбрасывается молча."""
    assert group_name("uid=ivanov,ou=people") == "uid=ivanov"


def test_empty_names_dropped() -> None:
    """Пустые значения в список не попадают."""
    assert group_names(["cn=,ou=groups", "  ", "cn=admins,ou=groups"]) == ["admins"]


# --- Признак отключённой записи ------------------------------------------------ #


def test_active_directory_disabled_bit_detected() -> None:
    """Бит ACCOUNTDISABLE распознаётся (MS-ADTS 2.2.16)."""
    assert is_account_disabled({"userAccountControl": 512 | AD_ACCOUNT_DISABLED_FLAG})


def test_normal_account_is_not_disabled() -> None:
    """Обычная учётная запись отключённой не считается."""
    assert not is_account_disabled({"userAccountControl": 512})


def test_absent_attribute_means_active() -> None:
    """У OpenLDAP такого атрибута нет, и это не повод закрывать доступ.

    Отключённые записи там отсеиваются поисковым фильтром либо перестают
    попадать в выборку, что обнаруживает синхронизация.
    """
    assert not is_account_disabled({})


def test_unreadable_attribute_does_not_block_login() -> None:
    """Мусор в атрибуте не закрывает человеку доступ.

    В худшем случае отключённая запись войдёт один раз и будет отсеяна
    следующей синхронизацией.
    """
    assert not is_account_disabled({"userAccountControl": "не число"})


# --- Многозначные атрибуты ------------------------------------------------------ #


def test_first_value_from_list() -> None:
    """LDAP многозначен: mail может содержать несколько адресов."""
    assert first_value({"mail": ["a@example.com", "b@example.com"]}, "mail") == "a@example.com"


def test_first_value_from_scalar() -> None:
    """Часть клиентов возвращает строку вместо списка."""
    assert first_value({"cn": "Иван Иванов"}, "cn") == "Иван Иванов"


@pytest.mark.parametrize("attributes", [{}, {"mail": []}, {"mail": "   "}, {"mail": None}])
def test_missing_value_is_none(attributes: dict[str, object]) -> None:
    """Отсутствующее и пустое значение неотличимы для вызывающего."""
    assert first_value(attributes, "mail") is None


def test_all_values_normalised() -> None:
    """Пустые элементы отбрасываются, пробелы обрезаются."""
    assert all_values({"memberOf": [" a ", "", "b"]}, "memberOf") == ["a", "b"]


def test_tls_modes_exclude_plaintext() -> None:
    """Режима без шифрования не существует.

    Простой bind передаёт пароль пользователя открытым текстом — это устройство
    протокола, и «просто ldap://» означало бы его утечку в сеть.
    """
    assert {str(mode) for mode in TlsMode} == {"ldaps", "starttls"}
