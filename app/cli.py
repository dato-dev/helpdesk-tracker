"""Служебные команды администрирования.

Точка входа объявлена в ``pyproject.toml`` как ``helpdesk``:

    uv run helpdesk create-admin admin@example.com
    uv run helpdesk set-password user@example.com
    uv run helpdesk check-config
    uv run helpdesk export-openapi web/openapi.json
    uv run helpdesk triage-eval
    uv run helpdesk worker

Команда ``create-admin`` решает проблему первой учётной записи: регистрация
через API выдаёт только роль ``user``, а назначить ``admin`` может лишь
существующий администратор. На чистой установке этот круг разрывается здесь.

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
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

if TYPE_CHECKING:
    from collections.abc import Callable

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


async def _create_admin_async(email: str) -> int:
    """Создать администратора или повысить существующего пользователя.

    Единственный путь к первой административной учётной записи: API назначение
    роли ``admin`` требует прав администратора, которых на чистой установке ещё
    ни у кого нет.
    """
    from pydantic import TypeAdapter, ValidationError  # noqa: PLC0415
    from pydantic.networks import EmailStr  # noqa: PLC0415

    from app.core.deps import ROLE_ADMIN  # noqa: PLC0415
    from app.core.security import hash_password  # noqa: PLC0415
    from app.db.models import User, UserRole  # noqa: PLC0415
    from app.db.session import SessionLocal  # noqa: PLC0415
    from app.repositories import users as users_repo  # noqa: PLC0415

    # Адрес проверяется теми же правилами, что и в API: иначе можно завести
    # учётную запись, под которой не получится войти. Так, домены .local и
    # .test зарезервированы и валидатором отвергаются.
    try:
        TypeAdapter(EmailStr).validate_python(email)
    except ValidationError as exc:
        print(f"Некорректный email: {exc.errors()[0]['msg']}", file=sys.stderr)  # noqa: T201
        return 1

    async with SessionLocal() as db:
        role = await users_repo.get_role_by_name(db, ROLE_ADMIN)
        if role is None:
            print(  # noqa: T201
                "Справочник ролей не заполнен. Выполните миграции: "
                "alembic -c app/alembic.ini upgrade head",
                file=sys.stderr,
            )
            return 1

        user = await users_repo.get_by_email(db, email)
        if user is None:
            password = _prompt_password()
            if password is None:
                return 1
            user = User(
                email=email,
                full_name=email.split("@")[0],
                password_hash=hash_password(password),
            )
            db.add(user)
            await db.flush()
            action = "создан"
        else:
            action = "найден"

        if await users_repo.get_user_role(db, user.id, role.id) is None:
            db.add(UserRole(user_id=user.id, role_id=role.id))
            await db.commit()
            print(f"Пользователь {email} {action}, роль admin выдана")  # noqa: T201
        else:
            await db.commit()
            print(f"Пользователь {email} {action}, роль admin уже была")  # noqa: T201

    return 0


def _create_admin(email: str) -> int:
    """Синхронная обёртка: argparse не умеет вызывать корутины."""
    return asyncio.run(_create_admin_async(email))


def _prompt_password() -> str | None:
    """Запросить пароль дважды и проверить его длину."""
    password = getpass.getpass("Пароль: ")
    if len(password) < MIN_PASSWORD_LENGTH:
        print(f"Пароль короче {MIN_PASSWORD_LENGTH} символов", file=sys.stderr)  # noqa: T201
        return None
    if password != getpass.getpass("Повторите пароль: "):
        print("Пароли не совпадают", file=sys.stderr)  # noqa: T201
        return None
    return password


def _worker() -> int:
    """Запустить фоновые задачи: доставку уведомлений и контроль сроков SLA.

    Отдельный процесс, а не поток внутри веб-приложения: реплик API несколько, и
    каждая запускала бы собственный экземпляр воркера, дублируя отправку.
    """
    from app.workers.runner import run  # noqa: PLC0415

    return run()


async def _triage_eval_async(sample: int) -> int:
    """Оценить качество классификатора на закрытом архиве.

    Скользящий контроль: каждая закрытая заявка по очереди исключается из
    архива, категория предсказывается по остальным и сравнивается с итоговой.
    Материал для экспериментальной главы и способ проверить, стоит ли менять
    порог уверенности: цифры до и после сравнимы, потому что выборка
    упорядочена, а не случайна.
    """
    from app.db.session import SessionLocal  # noqa: PLC0415
    from app.repositories import reference as reference_repo  # noqa: PLC0415
    from app.services import triage as service  # noqa: PLC0415

    async with SessionLocal() as db:
        quality = await service.assess(db, sample=sample)
        names = {item.id: item.name for item in await reference_repo.list_categories(db)}

    if quality.total == 0:
        print("В архиве нет закрытых заявок с категорией и посчитанным вектором")  # noqa: T201
        return 1

    print(f"Выборка: {quality.total} закрытых заявок")  # noqa: T201
    print(  # noqa: T201
        f"Покрытие: {quality.coverage:.1%} "
        f"({quality.answered} предложений, на остальных классификатор промолчал)"
    )
    print(f"Совпало с итоговой категорией: {quality.accuracy:.1%}")  # noqa: T201
    print()  # noqa: T201
    print(f"{'Категория':<28} {'Точность':>9} {'Полнота':>9} {'F1':>6} {'В выборке':>10}")  # noqa: T201
    for label, item in quality.per_class.items():
        name = names.get(label, f"#{label}")
        print(  # noqa: T201
            f"{name[:28]:<28} {item.precision:>8.1%} {item.recall:>8.1%} "
            f"{item.f1:>6.2f} {item.support:>10}"
        )
    return 0


def _triage_eval(sample: int) -> int:
    """Синхронная обёртка: argparse не умеет вызывать корутины."""
    return asyncio.run(_triage_eval_async(sample))


def _generate_secret() -> int:
    """Напечатать пригодный для JWT_SECRET ключ."""
    print(secrets.token_urlsafe(48))  # noqa: T201
    return 0


def main() -> int:
    """Разобрать аргументы и выполнить выбранную команду."""
    parser = argparse.ArgumentParser(prog="helpdesk", description="Администрирование HelpDesk")
    sub = parser.add_subparsers(dest="command", required=True)

    create_admin = sub.add_parser(
        "create-admin", help="Создать администратора или выдать роль admin существующему"
    )
    create_admin.add_argument("email", help="Email администратора")

    set_password = sub.add_parser("set-password", help="Задать пароль пользователю")
    set_password.add_argument("email", help="Email существующего пользователя")

    sub.add_parser("check-config", help="Проверить конфигурацию окружения")
    sub.add_parser("worker", help="Запустить фоновые задачи (уведомления, SLA)")
    sub.add_parser("generate-secret", help="Сгенерировать значение для JWT_SECRET")

    export = sub.add_parser("export-openapi", help="Выгрузить схему OpenAPI в файл")
    export.add_argument("path", nargs="?", default="web/openapi.json", help="Куда записать схему")

    triage_eval = sub.add_parser(
        "triage-eval", help="Оценить качество классификатора на закрытом архиве"
    )
    triage_eval.add_argument(
        "--sample", type=int, default=500, help="Сколько закрытых заявок взять в выборку"
    )

    args = parser.parse_args()
    # Таблица, а не цепочка проверок: она растёт с каждой командой, и ветвление
    # по строке в конце концов перестаёт читаться.
    commands: dict[str, Callable[[], int]] = {
        "create-admin": lambda: _create_admin(args.email),
        "set-password": lambda: _set_password(args.email),
        "check-config": _check_config,
        "export-openapi": lambda: _export_openapi(args.path),
        "triage-eval": lambda: _triage_eval(args.sample),
        "worker": _worker,
        "generate-secret": _generate_secret,
    }
    return commands[args.command]()


if __name__ == "__main__":
    raise SystemExit(main())
