"""Схемы интеграции с трекерами задач (M12)."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from app.domain.trackers import REFERENCE_PREFIX, LinkKind, LinkState, TrackerKind

Code = Annotated[
    str,
    StringConstraints(min_length=2, max_length=64, pattern=r"^[a-z0-9][a-z0-9-]*$"),
]


class GitHubSettingsIn(BaseModel):
    """Параметры установки GitHub App.

    Персональный токен не поддерживается намеренно: права приложения ограничены
    выбранными репозиториями и выданы организацией, а не человеком, — при его
    увольнении интеграция продолжает работать.
    """

    app_id: Annotated[str, StringConstraints(min_length=1, max_length=32)]
    installation_id: Annotated[str, StringConstraints(min_length=1, max_length=32)]
    # Приватный ключ приложения в формате PEM. При изменении настроек пустое
    # значение означает «оставить прежний»: наружу ключ не возвращается.
    private_key: str | None = Field(default=None, description="PEM; пусто — оставить прежний")


class GitHubSettingsOut(BaseModel):
    """Параметры установки без приватного ключа."""

    model_config = ConfigDict(from_attributes=True)

    app_id: str
    installation_id: str


class GitLabSettingsIn(BaseModel):
    """Токен доступа к проекту GitLab.

    Токен проекта, а не персональный: он принадлежит проекту, а не человеку, и
    переживает его увольнение. Интеграции достаточно области ``api`` на одном
    проекте.
    """

    # Пустое значение при изменении означает «оставить прежний»: наружу токен
    # не возвращается.
    token: str | None = Field(default=None, description="Пусто — оставить прежний")


class JiraSettingsIn(BaseModel):
    """Параметры доступа к проекту Jira.

    Адрес почты заполняется для облака: там токен предъявляется вместе с ним
    как Basic. В Data Center он не нужен — токен уходит как Bearer.
    """

    email: str | None = Field(default=None, description="Для облака; пусто — Data Center")
    token: str | None = Field(default=None, description="Пусто — оставить прежний")
    close_transition: str | None = Field(
        default=None,
        description="Имя или идентификатор перехода в завершающий статус; пусто — найти самим",
    )


class JiraSettingsOut(BaseModel):
    """Параметры доступа к Jira без токена."""

    model_config = ConfigDict(from_attributes=True)

    email: str | None
    close_transition: str | None


class TrackerIn(BaseModel):
    """Новое подключение к трекеру."""

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "code": "backend-github",
                    "name": "Бэкенд на GitHub",
                    "kind": "github",
                    "base_url": "https://api.github.com",
                    "project": "team/backend",
                    # nosec B105 — пример в документации, а не значение
                    "webhook_secret": "сгенерируйте длинную случайную строку",
                    "github": {
                        "app_id": "123456",
                        "installation_id": "7890123",
                        "private_key": "-----BEGIN RSA PRIVATE KEY-----\n…",
                    },
                }
            ]
        }
    )

    code: Code = Field(description="Код в адресе вебхука: /integrations/trackers/{code}")
    name: Annotated[str, StringConstraints(min_length=2, max_length=100)]
    kind: TrackerKind
    base_url: Annotated[str, StringConstraints(min_length=8, max_length=500)]
    project: Annotated[str, StringConstraints(min_length=1, max_length=255)]
    webhook_secret: Annotated[str, StringConstraints(min_length=16, max_length=128)] | None = None
    comments_internal: bool = True
    sync_status: bool = True
    github: GitHubSettingsIn | None = None
    gitlab: GitLabSettingsIn | None = None
    jira: JiraSettingsIn | None = None

    @model_validator(mode="after")
    def _settings_match_kind(self) -> Self:
        """Проверить, что параметры соответствуют виду трекера.

        Соединение без параметров доступа — настройка, которая обнаружится
        только при первой операции, у сотрудника, уже нажавшего кнопку.
        """
        if self.kind is TrackerKind.GITHUB:
            if self.github is None or not self.github.private_key:
                raise ValueError("Для GitHub обязательны параметры приложения и приватный ключ")
            if self.gitlab is not None:
                raise ValueError("Раздел gitlab допустим только для трекера GitLab")
        elif self.kind is TrackerKind.GITLAB:
            if self.gitlab is None or not self.gitlab.token:
                raise ValueError("Для GitLab обязателен токен проекта")
        elif self.kind is TrackerKind.JIRA:
            if self.jira is None or not self.jira.token:
                raise ValueError("Для Jira обязателен API-токен")
            # Ключ проекта Jira выглядит как наша ссылка на заявку: задача
            # «HD-17» в проекте с ключом HD неотличима от ссылки на заявку 17,
            # и связи начали бы заводиться к случайным обращениям.
            if self.project.strip().upper() == REFERENCE_PREFIX:
                raise ValueError(
                    f"Ключ проекта «{REFERENCE_PREFIX}» совпадает с префиксом ссылок на заявки; "
                    "выберите другой проект"
                )

        expected = {
            TrackerKind.GITHUB: "github",
            TrackerKind.GITLAB: "gitlab",
            TrackerKind.JIRA: "jira",
        }[self.kind]
        for name in ("github", "gitlab", "jira"):
            if name != expected and getattr(self, name) is not None:
                raise ValueError(f"Раздел {name} допустим только для соответствующего трекера")
        return self


class TrackerUpdate(BaseModel):
    """Изменение подключения.

    Отдельная схема, а не переиспользование ``TrackerIn``: вид трекера менять
    нельзя — вместе с ним поменялся бы смысл всех дочерних параметров и всех
    уже заведённых связей (SEC-11).
    """

    name: Annotated[str, StringConstraints(min_length=2, max_length=100)] | None = None
    base_url: Annotated[str, StringConstraints(min_length=8, max_length=500)] | None = None
    project: Annotated[str, StringConstraints(min_length=1, max_length=255)] | None = None
    webhook_secret: Annotated[str, StringConstraints(min_length=16, max_length=128)] | None = None
    is_active: bool | None = None
    comments_internal: bool | None = None
    sync_status: bool | None = None
    github: GitHubSettingsIn | None = None
    gitlab: GitLabSettingsIn | None = None
    jira: JiraSettingsIn | None = None


class TrackerOut(BaseModel):
    """Подключение к трекеру. Секреты не возвращаются."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    code: str
    name: str
    kind: TrackerKind
    is_active: bool
    base_url: str
    project: str
    # Признак «секрет задан» вместо самого секрета: администратору нужно знать,
    # настроен ли вебхук, а значение ему для этого не нужно.
    has_webhook_secret: bool
    account_id: str | None
    comments_internal: bool
    sync_status: bool
    github: GitHubSettingsOut | None
    # У GitLab возвращать нечего, кроме факта: сам токен наружу не уходит.
    has_gitlab_token: bool
    jira: JiraSettingsOut | None
    created_at: datetime
    updated_at: datetime


class TrackerCheckOut(BaseModel):
    """Итог проверки соединения."""

    account_id: str = Field(description="Учётная запись, от имени которой мы ходим в трекер")
    login: str
    project: str


class LinkIn(BaseModel):
    """Запрос на заведение задачи по заявке."""

    connection_id: int


class LinkOut(BaseModel):
    """Связь заявки с задачей трекера."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    connection_id: int
    tracker_name: str
    kind: LinkKind
    state: LinkState
    external_id: str | None
    url: str | None
    title: str | None
    last_synced_at: datetime | None
    created_at: datetime
