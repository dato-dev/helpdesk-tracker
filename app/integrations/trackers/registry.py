"""Подбор клиента по соединению (M12).

Реализации трекеров добавляются по одной. До появления своей реализации
соединение уже можно завести в настройках — и тогда операция обязана внятно
отказать, а не уронить проход воркера.

Клиенты кэшируются по соединению: у каждого свой токен установки со сроком
жизни в час, и новый клиент на каждую операцию означал бы новый токен на каждую
операцию — лишний запрос и лишний шаг к исчерпанию лимита частоты.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, assert_never

from app.domain.trackers import TrackerKind
from app.integrations.trackers.base import PermanentTrackerError
from app.integrations.trackers.github import GitHubTracker
from app.integrations.trackers.gitlab import GitLabTracker
from app.integrations.trackers.jira import JiraTracker

if TYPE_CHECKING:
    from app.core.config import Settings
    from app.db.models import TrackerConnection
    from app.integrations.trackers.base import IssueTracker


class SupportedTrackers:
    """Реестр реализованных трекеров."""

    def __init__(self, settings: Settings) -> None:
        self._timeout = settings.TRACKER_HTTP_TIMEOUT_SECONDS
        self._clients: dict[int, IssueTracker] = {}

    def resolve(self, connection: TrackerConnection) -> IssueTracker:
        """Вернуть клиент для соединения."""
        cached = self._clients.get(connection.id)
        if cached is not None:
            return cached

        client = self._build(connection)
        self._clients[connection.id] = client
        return client

    def _build(self, connection: TrackerConnection) -> IssueTracker:
        """Собрать клиент по виду трекера.

        Отсутствие параметров — постоянный отказ, а не повод для повторов:
        заполнить их некому, кроме администратора.

        ``assert_never`` превращает добавление нового ``TrackerKind`` без
        клиента в ошибку сборки, а не в молчаливую выдачу чужого клиента.
        """
        match connection.kind:
            case TrackerKind.GITHUB:
                installation = connection.github
                if installation is None:
                    raise PermanentTrackerError("Для соединения не заданы параметры GitHub App")
                return GitHubTracker(connection, installation, timeout=self._timeout)
            case TrackerKind.GITLAB:
                repository = connection.gitlab
                if repository is None:
                    raise PermanentTrackerError("Для соединения не задан токен проекта GitLab")
                return GitLabTracker(connection, repository, timeout=self._timeout)
            case TrackerKind.JIRA:
                project = connection.jira
                if project is None:
                    raise PermanentTrackerError("Для соединения не заданы параметры доступа к Jira")
                return JiraTracker(connection, project, timeout=self._timeout)
        assert_never(connection.kind)

    async def aclose(self) -> None:
        """Закрыть соединения клиентов."""
        for client in self._clients.values():
            await client.aclose()
        self._clients.clear()
