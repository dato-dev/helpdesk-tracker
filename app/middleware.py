"""HTTP-middleware приложения."""

from __future__ import annotations

from typing import TYPE_CHECKING

from fastapi.middleware.cors import CORSMiddleware

from app.core.config import settings

if TYPE_CHECKING:
    from fastapi import FastAPI


def register_middleware(app: FastAPI) -> None:
    """Подключить middleware приложения."""
    # Origin'ы задаются явным списком. Прежняя конфигурация подставляла "*" при
    # пустом значении, что вместе с allow_credentials=True открывало API любому
    # источнику и одновременно нарушало спецификацию CORS (SEC-04).
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type"],
        max_age=600,
    )
