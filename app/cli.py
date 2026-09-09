"""Служебные команды администрирования.

Точка входа объявлена в ``pyproject.toml`` как ``helpdesk``:

    uv run helpdesk set-password user@example.com
    uv run helpdesk check-config
    uv run helpdesk export-openapi web/openapi.json

Команда ``set-password`` нужна в том числе для учётных записей, созданных до
перехода на Argon2: хэши ``passlib`` формата ``$bcrypt-sha256$`` не читаются
новой реализацией и такие пароли подлежат сбросу (SEC-05).
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import secrets
import sys
from pathlib import Path
from urllib.parse import urlsplit

MIN_PASSWORD_LENGTH = 12

# Импорты app.core.* и app.db.* выполняются внутри команд намеренно. Модуль
# app.core.config валидирует окружение на импорте и падает, если конфигурация
# неполна, — а `generate-secret` нужен ровно в этот момент, когда JWT_SECRET
# ещё не задан. Верхнеуровневый импорт сделал бы команду недоступной.


async def _set_password_async(email: str) -> int:
    """Задать новый пароль пользователю по его email."""
    password = getpass.getpass("Новый пароль: ")
    if len(password) < MIN_PASSWORD_LENGTH:
        print(f"Пароль короче {MIN_PASSWORD_LENGTH} символов", file=sys.stderr)  # noqa: T201
        return 1
    if password != getpass.getpass("Повторите пароль: "):
        print("Пароли не совпадают", file=sys.stderr)  # noqa: T201
        return 1

    from app.core.security import hash_password  # noqa: PLC0415
    from app.db.session import SessionLocal  # noqa: PLC0415
    from app.repositories import users as users_repo  # noqa: PLC0415

    async with SessionLocal() as db:
        user = await users_repo.get_by_email(db, email)
        if user is None:
            print(f"Пользователь {email} не найден", file=sys.stderr)  # noqa: T201
            return 1
        user.password_hash = hash_password(password)
        await db.commit()

    print(f"Пароль пользователя {email} обновлён")  # noqa: T201
    return 0


def _set_password(email: str) -> int:
    """Синхронная обёртка: argparse не умеет вызывать корутины."""
    return asyncio.run(_set_password_async(email))


def _check_config() -> int:
    """Проверить, что конфигурация читается и проходит валидацию."""
    from pydantic import ValidationError  # noqa: PLC0415

    try:
        from app.core.config import get_settings  # noqa: PLC0415

        settings = get_settings()
    except ValidationError as exc:
        print("Конфигурация некорректна:", file=sys.stderr)  # noqa: T201
        for error in exc.errors():
            field = ".".join(str(part) for part in error["loc"]) or "(модель)"
            print(f"  {field}: {error['msg']}", file=sys.stderr)  # noqa: T201
        return 1
    # PostgresDsn — MultiHostUrl, поэтому разбираем через стандартный urllib и
    # заодно вырезаем пароль: вывод команды попадает в логи и в вывод CI.
    parsed = urlsplit(str(settings.DATABASE_URL))
    netloc = parsed.netloc.rsplit("@", 1)[-1]
    print(f"ENVIRONMENT        : {settings.ENVIRONMENT}")  # noqa: T201
    print(f"DATABASE_URL       : {parsed.scheme}://***@{netloc}{parsed.path}")  # noqa: T201
    print(f"CORS_ALLOW_ORIGINS : {settings.cors_origins or '(пусто)'}")  # noqa: T201
    print(f"JWT_ALG            : {settings.JWT_ALG}")  # noqa: T201
    print("JWT_SECRET         : задан, валиден")  # noqa: T201
    return 0


def _export_openapi(path: str) -> int:
    """Выгрузить схему OpenAPI в файл.

    Из неё генерируется типизированный клиент фронтенда (M7). Схема хранится в
    репозитории, а CI сверяет её с приложением: разошлись — сборка падает, и
    фронтенд не может молча отстать от API.
    """
    import json  # noqa: PLC0415

    from app.main import app  # noqa: PLC0415

    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    # Перевод строки в конце и отступы — чтобы файл был читаемым в diff'е.
    target.write_text(
        json.dumps(app.openapi(), ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(f"Схема OpenAPI записана в {target}")  # noqa: T201
    return 0


def _generate_secret() -> int:
    """Напечатать пригодный для JWT_SECRET ключ."""
    print(secrets.token_urlsafe(48))  # noqa: T201
    return 0


def main() -> int:
    """Разобрать аргументы и выполнить выбранную команду."""
    parser = argparse.ArgumentParser(prog="helpdesk", description="Администрирование HelpDesk")
    sub = parser.add_subparsers(dest="command", required=True)

    set_password = sub.add_parser("set-password", help="Задать пароль пользователю")
    set_password.add_argument("email", help="Email существующего пользователя")

    sub.add_parser("check-config", help="Проверить конфигурацию окружения")
    sub.add_parser("generate-secret", help="Сгенерировать значение для JWT_SECRET")

    export = sub.add_parser("export-openapi", help="Выгрузить схему OpenAPI в файл")
    export.add_argument("path", nargs="?", default="web/openapi.json", help="Куда записать схему")

    args = parser.parse_args()
    if args.command == "set-password":
        return _set_password(args.email)
    if args.command == "check-config":
        return _check_config()
    if args.command == "export-openapi":
        return _export_openapi(args.path)
    return _generate_secret()


if __name__ == "__main__":
    raise SystemExit(main())
