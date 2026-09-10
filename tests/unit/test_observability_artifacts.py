"""Согласованность дашборда и правил алертинга с метриками приложения.

Дашборды и алерты ломаются тихо: метрику переименовали, панель показывает
пустой график, алерт больше никогда не срабатывает — и об этом узнают в момент
аварии. Тест связывает артефакты с кодом.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
import yaml
from prometheus_client import Metric

from app.core import metrics

DASHBOARD = Path("deploy/observability/grafana-dashboard.json")
ALERTS = Path("deploy/observability/alerts.yml")

# Имена метрик в PromQL: префикс проекта плюс возможные суффиксы гистограммы,
# которые Prometheus добавляет сам и в коде не встречаются.
_METRIC_PATTERN = re.compile(r"\bhelpdesk_[a-z_]+\b")
_HISTOGRAM_SUFFIXES = ("_bucket", "_count", "_sum")


def _declared_metric_names() -> set[str]:
    """Собрать имена метрик, объявленных приложением."""
    names: set[str] = set()
    for collector in metrics.REGISTRY._collector_to_names:
        for metric in collector.collect():
            assert isinstance(metric, Metric)
            names.add(metric.name)
            # Счётчики отдаются как `name_total`, а обращаются к ним по обеим формам.
            if metric.type == "counter":
                names.add(f"{metric.name}_total")
    return names


def _referenced_metric_names(text: str) -> set[str]:
    """Извлечь имена метрик, на которые ссылается PromQL."""
    found = set()
    for raw in _METRIC_PATTERN.findall(text):
        base = next(
            (raw[: -len(suffix)] for suffix in _HISTOGRAM_SUFFIXES if raw.endswith(suffix)),
            raw,
        )
        found.add(base)
    return found


def test_artifacts_exist() -> None:
    """Артефакты наблюдаемости лежат в репозитории, а не только на стенде."""
    assert DASHBOARD.exists()
    assert ALERTS.exists()


def test_dashboard_is_valid_json() -> None:
    """Дашборд разбирается: Grafana откажется импортировать битый файл."""
    data = json.loads(DASHBOARD.read_text(encoding="utf-8"))
    assert data["uid"]
    assert data["panels"]


def test_alerts_are_valid_yaml() -> None:
    """Правила разбираются и содержат обязательные поля."""
    data = yaml.safe_load(ALERTS.read_text(encoding="utf-8"))
    for group in data["groups"]:
        for rule in group["rules"]:
            assert rule["expr"], f"{rule['alert']}: пустое выражение"
            assert rule["labels"]["severity"] in {"critical", "warning"}
            # Алерт без описания заставляет дежурного идти читать исходники.
            assert rule["annotations"]["summary"]
            assert rule["annotations"]["description"]


def test_dashboard_references_existing_metrics() -> None:
    """Панели ссылаются только на существующие метрики."""
    declared = _declared_metric_names()
    referenced = _referenced_metric_names(DASHBOARD.read_text(encoding="utf-8"))
    unknown = referenced - declared
    assert not unknown, f"панели ссылаются на несуществующие метрики: {sorted(unknown)}"


def test_alerts_reference_existing_metrics() -> None:
    """Правила ссылаются только на существующие метрики.

    Алерт на переименованную метрику не срабатывает никогда и создаёт ложное
    ощущение, что всё под контролем.
    """
    declared = _declared_metric_names()
    referenced = _referenced_metric_names(ALERTS.read_text(encoding="utf-8"))
    unknown = referenced - declared
    assert not unknown, f"правила ссылаются на несуществующие метрики: {sorted(unknown)}"


@pytest.mark.parametrize(
    "metric_name",
    [
        "helpdesk_http_requests_total",
        "helpdesk_http_request_duration_seconds",
        "helpdesk_db_pool_connections",
        "helpdesk_notifications_queue_depth",
        "helpdesk_sla_breaches_total",
        "helpdesk_auth_failures_total",
        # Фоновая доставка (M10): отказ воркера не виден по метрикам HTTP —
        # приём заявок продолжает работать, а уведомления молча не уходят.
        "helpdesk_notifications_sent_total",
        "helpdesk_notifications_failed_total",
        "helpdesk_notifications_dead_total",
        "helpdesk_notification_delivery_seconds",
        "helpdesk_sla_escalations_total",
        "helpdesk_worker_iterations_total",
        "helpdesk_worker_errors_total",
        "helpdesk_worker_last_success_timestamp",
    ],
)
def test_key_metric_is_watched(metric_name: str) -> None:
    """Ключевые метрики попадают либо на дашборд, либо в правила.

    Метрика, которую никто не смотрит, не даёт ничего, кроме расхода места.
    """
    watched = _referenced_metric_names(
        DASHBOARD.read_text(encoding="utf-8") + ALERTS.read_text(encoding="utf-8")
    )
    base = metric_name.removesuffix("_total")
    assert {metric_name, base} & watched, f"{metric_name} нигде не используется"


def test_metric_names_share_project_prefix() -> None:
    """Все метрики приложения начинаются с общего префикса.

    Он отделяет их от метрик рантайма и сторонних библиотек в общем хранилище.
    """
    generic: set[str] = set()
    for collector in metrics.REGISTRY._collector_to_names:
        for metric in collector.collect():
            if not metric.name.startswith("helpdesk_"):
                generic.add(metric.name)
    assert not generic, f"метрики без префикса: {sorted(generic)}"


def test_alert_expressions_have_hold_period() -> None:
    """У каждого правила задано `for`: без него алерт срабатывает на всплеске.

    Дежурного, разбуженного одиночным выбросом, следующий алерт уже не убедит.
    """
    data: dict[str, Any] = yaml.safe_load(ALERTS.read_text(encoding="utf-8"))
    without = [
        rule["alert"] for group in data["groups"] for rule in group["rules"] if not rule.get("for")
    ]
    assert not without, f"правила без выдержки: {without}"
