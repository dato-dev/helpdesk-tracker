"""Разбор дерева маршрутов приложения.

Начиная с FastAPI 0.141 ``include_router`` не переносит маршруты в
``app.routes``, а кладёт туда обёртку-включение: в списке лежат объекты
``_IncludedRouter``, а сами маршруты — внутри них, причём их ``path`` больше не
содержит префикса. Для маршрутизации это ничего не меняет, но всё, что
разбирает маршруты снаружи, ломается молча:

* метка метрики схлопнулась бы в ``/`` для всех списочных эндпоинтов, и
  разные ручки сложились бы в один временной ряд;
* тесты, проверяющие закрытость API, перестали бы находить маршруты и
  выродились бы в ноль проверок.

Обход собирает полные пути обратно. Он опирается на внутренние атрибуты
FastAPI, поэтому снабжён запасным вариантом и проверяется тестом, который
падает, если дерево перестало разбираться.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from fastapi.routing import APIRoute
from starlette.routing import compile_path

if TYPE_CHECKING:
    import re
    from collections.abc import Iterator

    from fastapi import FastAPI


def _join(prefix: str, path: str) -> str:
    """Склеить префикс включения с путём маршрута."""
    if not prefix:
        return path
    # Путь "/" внутри роутера с префиксом означает сам префикс со слэшем:
    # "/api/v1/tickets" + "/" -> "/api/v1/tickets/".
    return f"{prefix.rstrip('/')}{path}"


def _walk(routes: list[Any], prefix: str) -> Iterator[tuple[str, APIRoute]]:
    """Обойти список маршрутов, разворачивая включённые роутеры."""
    for route in routes:
        if isinstance(route, APIRoute):
            yield _join(prefix, route.path), route
            continue

        # Обёртка включения: префикс лежит в контексте, маршруты — в исходном
        # роутере. Имена приватные, поэтому берутся защищённо: при их
        # исчезновении обход просто не найдёт маршрутов, а тест это заметит.
        included = getattr(route, "original_router", None)
        context = getattr(route, "include_context", None)
        if included is not None and hasattr(included, "routes"):
            nested = getattr(context, "prefix", "") or ""
            yield from _walk(included.routes, _join(prefix, nested))


def iter_api_routes(app: FastAPI) -> Iterator[tuple[str, APIRoute]]:
    """Выдать все маршруты приложения вместе с полными путями."""
    yield from _walk(list(app.routes), "")


def build_endpoint_index(app: FastAPI) -> list[tuple[re.Pattern[str], str]]:
    """Собрать соответствие «путь запроса → шаблон маршрута».

    Шаблон нужен как метка метрики: ``/api/v1/tickets/{ticket_id}`` даёт один
    временной ряд, тогда как фактический путь заводил бы ряд на каждую заявку.

    Более длинные шаблоны идут первыми: ``/api/v1/tickets/{id}/comments`` должен
    проверяться раньше, чем ``/api/v1/tickets/{id}``.
    """
    index: list[tuple[re.Pattern[str], str]] = []
    for path, _route in iter_api_routes(app):
        pattern, _fmt, _converters = compile_path(path)
        index.append((pattern, path))
    index.sort(key=lambda item: len(item[1]), reverse=True)
    return index


def match_endpoint(index: list[tuple[re.Pattern[str], str]], path: str) -> str | None:
    """Найти шаблон маршрута, которому соответствует путь запроса."""
    for pattern, template in index:
        if pattern.fullmatch(path):
            return template
    return None


def http_methods(route: APIRoute) -> frozenset[str]:
    """Вернуть HTTP-методы маршрута без служебных.

    ``APIRoute.methods`` объявлен как ``set[str] | None``, поэтому проверку на
    ``None`` пришлось бы повторять в каждом месте разбора. HEAD и OPTIONS
    отбрасываются: их добавляет фреймворк, отдельными эндпоинтами они не
    являются.
    """
    return frozenset(route.methods or ()) - {"HEAD", "OPTIONS"}
