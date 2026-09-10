"""Правила внешней аутентификации.

Проверочные значения PKCE и ``at_hash`` сверяются с контрольными примерами
спецификаций, а не с результатом собственной реализации: тест «функция
возвращает то, что вернула» подтверждает лишь то, что она детерминирована.
"""

from __future__ import annotations

import pytest

from app.domain.identity import (
    ALLOWED_ID_TOKEN_ALGORITHMS,
    ProviderKind,
    access_token_hash,
    at_hash_matches,
    email_domain_allowed,
    managed_roles,
    map_roles,
    normalize_email,
    pkce_challenge,
)

# RFC 7636, Appendix B.
RFC7636_VERIFIER = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"
RFC7636_CHALLENGE = "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"

# OpenID Connect Core 1.0, Appendix A.3.
OIDC_ACCESS_TOKEN = "jHkWEdUXMU1BwAsC4vtUsZwnNvTIxEl0z9K3vx5KF0Y"
OIDC_AT_HASH = "77QmUPtjPfzWtF2AnpK9RQ"

RULES = {"helpdesk-admins": "admin", "helpdesk-agents": "agent", "it-leads": "admin"}


# --- PKCE -------------------------------------------------------------------- #


def test_challenge_matches_specification_vector() -> None:
    """Проверочное значение совпадает с примером RFC 7636."""
    assert pkce_challenge(RFC7636_VERIFIER) == RFC7636_CHALLENGE


def test_challenge_has_no_padding() -> None:
    """Кодирование без выравнивания: символ «=» в адресе пришлось бы экранировать."""
    assert "=" not in pkce_challenge("a" * 43)


def test_challenge_depends_on_verifier() -> None:
    """Разным проверочным значениям соответствуют разные вызовы."""
    assert pkce_challenge("a" * 43) != pkce_challenge("b" * 43)


# --- at_hash ----------------------------------------------------------------- #


def test_at_hash_matches_specification_vector() -> None:
    """Значение совпадает с примером OIDC Core."""
    assert access_token_hash("RS256", OIDC_ACCESS_TOKEN) == OIDC_AT_HASH


@pytest.mark.parametrize(("algorithm", "length"), [("RS256", 16), ("RS384", 24), ("RS512", 32)])
def test_hash_length_follows_algorithm(algorithm: str, length: int) -> None:
    """Берётся левая половина хэша той же разрядности, что и подпись.

    Фиксированные 16 байт дали бы для ES512 значение, не совпадающее с
    провайдерским, и вход отказывал бы без внятной причины.
    """
    import base64  # noqa: PLC0415 — нужен только для проверки длины

    raw = base64.urlsafe_b64decode(access_token_hash(algorithm, OIDC_ACCESS_TOKEN) + "==")
    assert len(raw) == length


def test_matching_hash_accepted() -> None:
    """Верное значение проходит сверку."""
    assert at_hash_matches("RS256", OIDC_ACCESS_TOKEN, OIDC_AT_HASH)


def test_hash_of_other_token_rejected() -> None:
    """Access-токен из другой выдачи не принимается.

    Ради этого claim и существует: без сверки в паре с `id_token` мог бы прийти
    чужой access-токен, и приложение обратилось бы с ним к провайдеру от имени
    не того пользователя.
    """
    assert not at_hash_matches("RS256", "совершенно-другой-токен", OIDC_AT_HASH)


def test_unknown_algorithm_does_not_pass() -> None:
    """Неизвестный алгоритм — отказ, а не исключение наружу."""
    assert not at_hash_matches("XX999", OIDC_ACCESS_TOKEN, OIDC_AT_HASH)


def test_unknown_algorithm_is_reported_when_computing() -> None:
    """При явном вычислении неизвестный алгоритм — ошибка вызывающего."""
    with pytest.raises(ValueError, match="не поддерживается"):
        access_token_hash("XX999", OIDC_ACCESS_TOKEN)


# --- Разрешённые алгоритмы подписи ------------------------------------------- #


@pytest.mark.parametrize("algorithm", ["none", "None", "HS256", "HS384", "HS512"])
def test_symmetric_and_empty_algorithms_forbidden(algorithm: str) -> None:
    """Симметричная подпись и её отсутствие недопустимы.

    Ключи приходят из JWKS провайдера и публичны. Приняв HS256, мы согласились
    бы проверять подпись ключом, который известен всем, — классическая подмена
    алгоритма. ``none`` не проверяет подпись вовсе.
    """
    assert algorithm not in ALLOWED_ID_TOKEN_ALGORITHMS


@pytest.mark.parametrize("algorithm", ["RS256", "ES256", "PS256"])
def test_asymmetric_algorithms_allowed(algorithm: str) -> None:
    """Асимметричные алгоритмы принимаются."""
    assert algorithm in ALLOWED_ID_TOKEN_ALGORITHMS


# --- Сопоставление групп с ролями -------------------------------------------- #


def test_group_maps_to_role() -> None:
    """Группа каталога превращается в роль системы."""
    assert map_roles(["helpdesk-agents"], RULES) == {"agent"}


def test_several_groups_give_several_roles() -> None:
    """Все совпавшие группы учитываются."""
    assert map_roles(["helpdesk-agents", "helpdesk-admins"], RULES) == {"agent", "admin"}


def test_different_groups_may_give_one_role() -> None:
    """Две группы могут вести к одной роли — это не ошибка настройки."""
    assert map_roles(["helpdesk-admins", "it-leads"], RULES) == {"admin"}


def test_unknown_groups_are_ignored() -> None:
    """Группы, которых нет в правилах, не влияют ни на что."""
    assert map_roles(["маркетинг", "бухгалтерия"], RULES, "user") == {"user"}


def test_default_role_applies_when_nothing_matched() -> None:
    """Без совпадений выдаётся роль по умолчанию.

    Иначе сотрудник, забытый администратором каталога, входил бы вообще без прав
    и видел пустой экран вместо понятного отказа.
    """
    assert map_roles([], RULES, "user") == {"user"}


def test_default_role_is_not_added_to_matched() -> None:
    """При совпадении роль по умолчанию не примешивается."""
    assert map_roles(["helpdesk-admins"], RULES, "user") == {"admin"}


def test_without_default_role_result_may_be_empty() -> None:
    """Отсутствие роли по умолчанию — допустимая настройка."""
    assert map_roles([], RULES) == frozenset()


def test_managed_roles_cover_rules_and_default() -> None:
    """Управляемыми считаются только роли из правил.

    Роль, выданную вручную и в правилах не упомянутую, синхронизация не снимет:
    иначе первый вход администратора через SSO лишил бы его прав, выданных до
    подключения провайдера.
    """
    assert managed_roles(RULES, "user") == {"admin", "agent", "user"}
    assert "superuser" not in managed_roles(RULES, "user")


# --- Адреса ------------------------------------------------------------------ #


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("  User@Example.COM ", "user@example.com"), ("a@b.c", "a@b.c")],
)
def test_email_normalised(raw: str, expected: str) -> None:
    """Регистр и пробелы не должны заводить человеку вторую учётную запись."""
    assert normalize_email(raw) == expected


def test_empty_domain_list_allows_everyone() -> None:
    """Пустой список означает «ограничения нет»."""
    assert email_domain_allowed("someone@anywhere.test", [])


def test_allowed_domain_passes() -> None:
    """Адрес из разрешённого домена проходит."""
    assert email_domain_allowed("ivanov@example.com", ["example.com", "corp.example.com"])


def test_foreign_domain_rejected() -> None:
    """Посторонний домен не проходит.

    Ограничение нужно провайдерам с открытой регистрацией: без него в систему
    войдёт любой владелец учётной записи в этом облаке.
    """
    assert not email_domain_allowed("stranger@gmail.com", ["example.com"])


def test_subdomain_is_not_the_same_domain() -> None:
    """Поддомен разрешённым не становится: сравнение точное."""
    assert not email_domain_allowed("ivanov@evil.example.com", ["example.com"])


def test_domain_comparison_ignores_case() -> None:
    """Регистр домена значения не имеет (RFC 5321)."""
    assert email_domain_allowed("Ivanov@EXAMPLE.com", ["Example.COM"])


def test_provider_kinds_are_stable_strings() -> None:
    """Значения попадают в базу и в адреса, поэтому зафиксированы."""
    assert [str(kind) for kind in ProviderKind] == ["oidc", "ldap", "saml"]
