"""Правила внешней аутентификации.

Модуль ограничен стандартной библиотекой: сопоставление групп каталога с ролями
системы, вычисление проверочных значений PKCE и ``at_hash`` — чистые функции, и
проверяются они без провайдера, без сети и без базы.

Здесь же собраны требования протокола, которые легко исполнить неверно и трудно
заметить: усечение хэша ровно наполовину, выбор хэш-функции по алгоритму
подписи, сравнение за постоянное время.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
from enum import StrEnum
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping


class ProviderKind(StrEnum):
    """Тип внешнего источника личности.

    LDAP и SAML объявлены заранее: они входят в тот же milestone, и заводить
    ради них второе перечисление с теми же значениями пришлось бы всё равно.
    """

    OIDC = "oidc"
    LDAP = "ldap"
    SAML = "saml"


# Алгоритмы подписи `id_token`, которые принимаются. Список закрытый и
# симметричных алгоритмов не содержит: ключи приходят из JWKS провайдера, и
# HS256 позволил бы подписать токен публичным ключом, который и так известен
# всем, — классическая подмена алгоритма.
ALLOWED_ID_TOKEN_ALGORITHMS = frozenset(
    {"RS256", "RS384", "RS512", "ES256", "ES384", "ES512", "PS256", "PS384", "PS512"}
)

# Соответствие алгоритма подписи хэш-функции для `at_hash` (OIDC Core 3.1.3.6):
# берётся хэш той же разрядности, что и у алгоритма подписи.
_HASH_BY_SUFFIX = {"256": hashlib.sha256, "384": hashlib.sha384, "512": hashlib.sha512}


def pkce_challenge(verifier: str) -> str:
    """Вычислить `code_challenge` методом S256 (RFC 7636 §4.2).

    Только S256: метод ``plain`` передаёт проверочное значение открытым текстом
    в первом же запросе, и перехвативший адрес авторизации получает всё
    необходимое, чтобы обменять чужой код.
    """
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")


def access_token_hash(algorithm: str, access_token: str) -> str:
    """Вычислить `at_hash` для access-токена (OIDC Core 3.1.3.6).

    Берётся левая половина хэша — именно половина, а не первые 16 байт: для
    ES512 это 32 байта, и фиксированная длина дала бы значение, не совпадающее
    с провайдерским.
    """
    hasher = _HASH_BY_SUFFIX.get(algorithm[-3:])
    if hasher is None:
        raise ValueError(f"Алгоритм {algorithm} не поддерживается для at_hash")
    # UTF-8, а не ASCII: настоящий access-токен состоит из символов b64token
    # (RFC 6750 §2.1), и для него кодировки совпадают. Но токен приходит извне, и
    # строгая кодировка превратила бы испорченное значение в исключение прямо
    # посреди проверки подписи вместо честного «хэш не совпал».
    digest = hasher(access_token.encode("utf-8")).digest()
    return base64.urlsafe_b64encode(digest[: len(digest) // 2]).decode("ascii").rstrip("=")


def at_hash_matches(algorithm: str, access_token: str, claimed: str) -> bool:
    """Сверить `at_hash` из `id_token` с фактическим access-токеном.

    Связывает два токена между собой: без проверки пришедший в том же ответе
    access-токен мог бы принадлежать другой выдаче, и приложение обратилось бы с
    ним к провайдеру от имени не того пользователя.

    Сравнение за постоянное время: обычное ``==`` прекращает сравнение на первом
    различии, и по времени ответа значение подбирается побайтово.
    """
    try:
        expected = access_token_hash(algorithm, access_token)
    except ValueError:
        return False
    return hmac.compare_digest(expected, claimed)


def map_roles(
    groups: Iterable[str],
    rules: Mapping[str, str],
    default_role: str | None = None,
) -> frozenset[str]:
    """Определить роли системы по группам пользователя в каталоге.

    Сопоставление задаётся данными, а не кодом: названия групп в каждой
    организации свои, и правка кода ради новой группы означала бы релиз.

    Роль по умолчанию выдаётся, когда ни одна группа не сопоставлена. Без неё
    сотрудник, забытый администратором каталога, входил бы в систему вообще без
    прав и видел пустой экран вместо понятного отказа.
    """
    mapped = {rules[group] for group in groups if group in rules}
    if not mapped and default_role is not None:
        return frozenset({default_role})
    return frozenset(mapped)


def managed_roles(rules: Mapping[str, str], default_role: str | None = None) -> frozenset[str]:
    """Роли, которыми распоряжается сопоставление.

    Синхронизация трогает только их. Роль, выданную вручную и не упомянутую в
    правилах, вход через каталог не снимет: иначе первый же вход администратора
    через SSO лишил бы его прав, выданных до подключения провайдера.
    """
    roles = set(rules.values())
    if default_role is not None:
        roles.add(default_role)
    return frozenset(roles)


def normalize_email(value: str) -> str:
    """Привести адрес к виду, пригодному для сравнения.

    Доменная часть регистронезависима по RFC 5321; локальная формально
    регистрозависима, но ни один почтовый сервер этим не пользуется, а
    расхождение в регистре завело бы пользователю вторую учётную запись при
    входе через каталог.
    """
    return value.strip().lower()


def email_domain_allowed(email: str, allowed: Iterable[str]) -> bool:
    """Проверить, что адрес принадлежит разрешённому домену.

    Пустой список означает «ограничения нет». Ограничение нужно провайдерам с
    открытой регистрацией (Google Workspace, Microsoft Entra ID): без него в
    систему войдёт любой владелец учётной записи в этом облаке, а не только
    сотрудник организации.
    """
    domains = [item.strip().lower() for item in allowed if item.strip()]
    if not domains:
        return True
    _, _, domain = normalize_email(email).rpartition("@")
    return domain in domains
