"""Манифесты Kubernetes (M9).

Кластера здесь нет и не нужно: проверяется то, что ломается молча и
обнаруживается на стенде через неделю — селектор сервиса, не находящий ни
одного пода, рабочая нагрузка, не накрытая сетевой политикой, забытый
`:latest`.

Разбор идёт по самим файлам, а не по выводу `kubectl kustomize`: набор должен
запускаться на машине без kubectl, как и остальные быстрые тесты.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, get_args

import pytest
import yaml
from pydantic import SecretStr

from app.core.config import Settings

K8S = Path("k8s")

# Рабочие нагрузки приложения. Список явный: молчаливое «нашли, что нашли»
# перестало бы замечать нагрузку, которую забыли накрыть политикой.
WORKLOADS = frozenset({"frontend", "backend", "worker", "postgres", "valkey", "migrations"})

NAME_LABEL = "app.kubernetes.io/name"


def _documents() -> list[dict[str, Any]]:
    """Все объекты из манифестов, кроме образца секрета.

    Образец в сборку не входит: он содержит слово «ЗАМЕНИТЬ» вместо значений, и
    применённый по недосмотру дал бы систему с предсказуемым ключом подписи
    токенов (SEC-03).
    """
    found: list[dict[str, Any]] = []
    for path in sorted(K8S.glob("[0-9][0-9]-*.yaml")):
        if path.name == "11-secret.example.yaml":
            continue
        found += [item for item in yaml.safe_load_all(path.read_text(encoding="utf-8")) if item]
    return found


DOCUMENTS = _documents()
KUSTOMIZATION = yaml.safe_load((K8S / "kustomization.yaml").read_text(encoding="utf-8"))


def _of_kind(kind: str) -> list[dict[str, Any]]:
    """Объекты одного вида."""
    return [item for item in DOCUMENTS if item["kind"] == kind]


def _pod_specs() -> list[tuple[str, dict[str, Any]]]:
    """Описания подов всех рабочих нагрузок вместе с именем владельца."""
    return [
        (item["metadata"]["name"], item["spec"]["template"]["spec"])
        for item in DOCUMENTS
        if item["kind"] in {"Deployment", "StatefulSet", "Job"}
    ]


def _containers(spec: dict[str, Any]) -> list[dict[str, Any]]:
    """Контейнеры пода, включая инициализирующие."""
    return [*spec.get("initContainers", []), *spec.get("containers", [])]


# --- Целостность сборки ------------------------------------------------------------ #


def test_every_manifest_is_in_the_kustomization() -> None:
    """Каждый манифест собирается.

    Файл, забытый в `resources`, существует в репозитории и не существует в
    кластере — расхождение, которое обнаруживается по отсутствующей политике.

    Свои манифесты пронумерованы порядком применения. Всё остальное, что
    оказалось в каталоге, — чужое: скачанный релизом набор CRD, `kubeconfig`
    администратора. Собирать такое вместе с приложением нельзя, поэтому набор
    ограничен номерованными именами.
    """
    listed = set(KUSTOMIZATION["resources"])
    present = {
        path.name for path in K8S.glob("[0-9][0-9]-*.yaml") if path.name != "11-secret.example.yaml"
    }

    assert present == listed


def test_secret_example_is_not_applied() -> None:
    """Образец секрета в сборку не входит."""
    assert "11-secret.example.yaml" not in KUSTOMIZATION["resources"]


# --- Образы -------------------------------------------------------------------------- #


def test_no_latest_tag_anywhere() -> None:
    """Нигде нет `latest`.

    Иначе «выкатили» и «работает то, что выкатили» перестают совпадать: тег
    остаётся прежним, а образ под ним меняется (OPS-07).
    """
    images = [container["image"] for _, spec in _pod_specs() for container in _containers(spec)]

    assert images
    assert not [image for image in images if image.endswith(":latest") or ":" not in image]


def test_application_images_are_versioned_in_one_place() -> None:
    """Версия образов приложения задаётся преобразованием kustomize.

    Конвейер меняет одну строку, и она расходится по всем манифестам.
    """
    transformed = {item["name"]: item["newTag"] for item in KUSTOMIZATION["images"]}

    assert set(transformed) == {
        "dato1/helpdesk-tracker-backend",
        "dato1/helpdesk-tracker-frontend",
    }
    # Версионный тег, а не подвижный: `latest` здесь означал бы, что выкатить
    # можно, а понять, что именно выкачено, — нет.
    assert all(tag.startswith("v") for tag in transformed.values())


def test_postgres_image_carries_pgvector() -> None:
    """База поднимается на образе с расширением vector.

    Без него не пройдёт миграция M14, и выяснится это на первой же установке.
    """
    images = [
        container["image"]
        for name, spec in _pod_specs()
        if name == "helpdesk-postgres"
        for container in _containers(spec)
    ]

    assert all("pgvector" in image for image in images)


# --- Безопасность подов ---------------------------------------------------------------- #


@pytest.mark.parametrize(("name", "spec"), _pod_specs(), ids=lambda value: str(value)[:40])
def test_pod_runs_without_an_api_token(name: str, spec: dict[str, Any]) -> None:
    """Токен учётной записи не монтируется.

    Ни один компонент не разговаривает с API Kubernetes, а смонтированный токен
    — готовый ключ для того, кто получил выполнение кода в контейнере.
    """
    assert spec["serviceAccountName"].startswith("helpdesk-")
    assert spec["automountServiceAccountToken"] is False


@pytest.mark.parametrize(("name", "spec"), _pod_specs(), ids=lambda value: str(value)[:40])
def test_pod_runs_as_non_root(name: str, spec: dict[str, Any]) -> None:
    """Под работает не от root и с профилем seccomp."""
    context = spec["securityContext"]

    assert context["runAsNonRoot"] is True
    assert context["runAsUser"] != 0
    assert context["seccompProfile"]["type"] == "RuntimeDefault"


@pytest.mark.parametrize(("name", "spec"), _pod_specs(), ids=lambda value: str(value)[:40])
def test_containers_are_locked_down(name: str, spec: dict[str, Any]) -> None:
    """У каждого контейнера корень только для чтения, нет прав на повышение и
    сброшены все возможности ядра.

    Проверяются и инициализирующие контейнеры: они выполняются в том же поде и
    с тем же доступом к сети.
    """
    for container in _containers(spec):
        context = container["securityContext"]
        assert context["readOnlyRootFilesystem"] is True, container["name"]
        assert context["allowPrivilegeEscalation"] is False, container["name"]
        assert context["capabilities"]["drop"] == ["ALL"], container["name"]


@pytest.mark.parametrize(("name", "spec"), _pod_specs(), ids=lambda value: str(value)[:40])
def test_containers_declare_resources(name: str, spec: dict[str, Any]) -> None:
    """Запросы и пределы заданы.

    Под без запроса планировщик ставит куда угодно, а под без предела уносит с
    собой узел.
    """
    for container in _containers(spec):
        resources = container["resources"]
        assert resources["requests"]["cpu"], container["name"]
        assert resources["limits"]["memory"], container["name"]


# --- Сервисы и пробы --------------------------------------------------------------------- #


def test_every_service_finds_its_pods() -> None:
    """Селектор каждого сервиса находит рабочую нагрузку.

    Сервис, не находящий ни одного пода, отвечает отказом соединения, и
    выясняется это уже на стенде.
    """
    labels = [
        item["spec"]["template"]["metadata"]["labels"]
        for item in DOCUMENTS
        if item["kind"] in {"Deployment", "StatefulSet"}
    ]

    for service in _of_kind("Service"):
        selector = service["spec"]["selector"]
        matched = [
            item
            for item in labels
            if all(item.get(key) == value for key, value in selector.items())
        ]
        assert matched, service["metadata"]["name"]


def test_workloads_declare_probes() -> None:
    """У долгоживущих нагрузок есть проба готовности.

    Без неё под попадает в балансировку до того, как сможет отвечать.
    """
    for item in DOCUMENTS:
        if item["kind"] not in {"Deployment", "StatefulSet"}:
            continue
        for container in item["spec"]["template"]["spec"]["containers"]:
            assert "readinessProbe" in container, item["metadata"]["name"]
            assert "livenessProbe" in container, item["metadata"]["name"]


def test_worker_runs_in_a_single_copy() -> None:
    """Воркер — одна реплика и стратегия Recreate.

    Длинный опрос Telegram второго экземпляра не переживёт: Bot API отдаёт
    обновление тому, кто попросил первым (ADR-0019).
    """
    worker = next(
        item for item in _of_kind("Deployment") if item["metadata"]["name"] == "helpdesk-worker"
    )

    assert worker["spec"]["replicas"] == 1
    assert worker["spec"]["strategy"]["type"] == "Recreate"


# --- Сетевые политики ---------------------------------------------------------------------- #


def _policy_targets(policy: dict[str, Any]) -> set[str]:
    """Какие нагрузки выбирает политика."""
    selector = policy["spec"]["endpointSelector"]
    if not selector:
        return set(WORKLOADS)

    names: set[str] = set()
    value = selector.get("matchLabels", {}).get(NAME_LABEL)
    if value:
        names.add(value)
    for expression in selector.get("matchExpressions", []):
        if expression["key"] == NAME_LABEL and expression["operator"] == "In":
            names |= set(expression["values"])
    return names


def test_every_workload_is_covered_by_a_policy() -> None:
    """Каждая нагрузка накрыта политикой по обоим направлениям.

    Эндпоинт, не выбранный ни одной политикой, в Cilium остаётся полностью
    открытым: запрет по умолчанию включается самим фактом выбора.

    Эту проверку не делает checkov: он ищет NetworkPolicy из networking.k8s.io и
    про CiliumNetworkPolicy не знает.
    """
    policies = _of_kind("CiliumNetworkPolicy")
    ingress = {
        name
        for policy in policies
        if "ingress" in policy["spec"]
        for name in _policy_targets(policy)
    }
    egress = {
        name
        for policy in policies
        if "egress" in policy["spec"]
        for name in _policy_targets(policy)
    }

    assert ingress >= WORKLOADS
    assert egress >= WORKLOADS


def test_default_deny_selects_everything() -> None:
    """Запрет по умолчанию действует на всё пространство имён."""
    deny = next(
        policy
        for policy in _of_kind("CiliumNetworkPolicy")
        if policy["metadata"]["name"] == "default-deny"
    )

    assert deny["spec"]["endpointSelector"] == {}
    # Правило без единого селектора не разрешает ничего, но переводит
    # направление в режим запрета.
    assert deny["spec"]["ingress"] == [{}]
    assert deny["spec"]["egress"] == [{}]


def test_outbound_traffic_excludes_private_networks() -> None:
    """Выход в интернет не открывает внутреннюю сеть организации.

    Иначе «интернет-правило» стало бы способом дотянуться до соседнего сервиса.
    """
    egress = next(
        policy
        for policy in _of_kind("CiliumNetworkPolicy")
        if policy["metadata"]["name"] == "app-egress"
    )
    world = [rule for rule in egress["spec"]["egress"] if "toCIDRSet" in rule]

    assert world
    excluded = set(world[0]["toCIDRSet"][0]["except"])
    assert {"10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"} <= excluded
    # Служба метаданных облака: классический адрес, с которого утекают учётные
    # данные узла.
    assert "169.254.169.254/32" in excluded


def test_database_is_not_reachable_from_the_frontend() -> None:
    """К базе ходят только API, воркер и миграции.

    Скомпрометированный фронтенд не должен получать прямой доступ к PostgreSQL
    — ради этого политики и пишутся.
    """
    policy = next(
        item
        for item in _of_kind("CiliumNetworkPolicy")
        if item["metadata"]["name"] == "postgres-ingress"
    )
    allowed = {
        endpoint["matchLabels"][NAME_LABEL]
        for rule in policy["spec"]["ingress"]
        for endpoint in rule.get("fromEndpoints", [])
    }

    assert allowed == {"backend", "worker", "migrations"}


# --- Вход ------------------------------------------------------------------------------------ #


def test_gateway_terminates_tls_and_redirects_plain_http() -> None:
    """Шлюз завершает TLS, а открытый порт только перенаправляет.

    Пускать систему по HTTP нельзя: refresh-токен уезжает в cookie, помеченную
    Secure.
    """
    gateway = _of_kind("Gateway")[0]
    listeners = {item["name"]: item for item in gateway["spec"]["listeners"]}

    assert listeners["https"]["protocol"] == "HTTPS"
    assert listeners["https"]["tls"]["mode"] == "Terminate"

    redirect = next(
        route
        for route in _of_kind("HTTPRoute")
        if route["metadata"]["name"] == "helpdesk-https-redirect"
    )
    filters = redirect["spec"]["rules"][0]["filters"]
    assert filters[0]["requestRedirect"]["scheme"] == "https"


def test_metrics_are_not_routed_outside() -> None:
    """Наружу не выведены ни метрики, ни пробы.

    `/metrics` нельзя закрыть аутентификацией — Prometheus её не умеет, —
    поэтому его закрывает сеть.
    """
    routes = [
        rule
        for route in _of_kind("HTTPRoute")
        if route["metadata"]["name"] == "helpdesk"
        for rule in route["spec"]["rules"]
    ]
    paths = [match["path"]["value"] for rule in routes for match in rule.get("matches", [])]

    assert paths == ["/api", "/"]


# --- Настройки --------------------------------------------------------------------------- #


def _config_data() -> dict[str, str]:
    """Ключи ConfigMap приложения."""
    config = next(
        item for item in _of_kind("ConfigMap") if item["metadata"]["name"] == "helpdesk-config"
    )
    data: dict[str, str] = config["data"]
    return data


def _secret_example() -> dict[str, str]:
    """Ключи образца секрета: в сборку он не входит и разбирается отдельно."""
    document = yaml.safe_load((K8S / "11-secret.example.yaml").read_text(encoding="utf-8"))
    keys: dict[str, str] = document["stringData"]
    return keys


def test_config_keys_are_real_settings() -> None:
    """Каждый ключ ConfigMap и Secret — поле `Settings`.

    `Settings` объявлен с `extra="forbid"`: одна опечатка в имени переменной
    роняет не эту настройку, а старт всех подов сразу. Ошибка при этом видна
    только в логе упавшего контейнера, поэтому проверяется здесь.
    """
    fields = set(Settings.model_fields)
    unknown = sorted((set(_config_data()) | set(_secret_example())) - fields)

    assert unknown == [], f"нет таких полей в Settings: {unknown}"


def test_config_and_secret_do_not_define_the_same_key() -> None:
    """Ключ задан в одном месте.

    В `envFrom` Secret идёт вторым и молча перекрывает ConfigMap. Значение,
    объявленное дважды, означает, что читающий манифест и работающее
    приложение видят разное.
    """
    both = sorted(set(_config_data()) & set(_secret_example()))

    assert both == [], f"задано и в ConfigMap, и в Secret: {both}"


def test_connection_pool_fits_the_database() -> None:
    """Пулы всех реплик помещаются в `max_connections` PostgreSQL.

    Умолчание образа — сто соединений, три из них зарезервированы за
    суперпользователем. Реплик у бэкенда столько, сколько разрешил HPA, и
    расширение пула проявляется не на выкатке, а под нагрузкой — отказом
    `sorry, too many clients already` у того, кто не масштабировался.
    """
    data = _config_data()
    per_replica = int(data["DATABASE_POOL_SIZE"]) + int(data["DATABASE_POOL_MAX_OVERFLOW"])

    backend = next(
        item
        for item in _of_kind("HorizontalPodAutoscaler")
        if "backend" in item["metadata"]["name"]
    )
    # Воркер и Job миграций держат по своему пулу — отсюда две лишние единицы.
    connections = per_replica * (backend["spec"]["maxReplicas"] + 2)

    assert connections <= 100 - 3, f"до {connections} соединений при пределе 97"


def test_worker_metrics_settings_match_its_manifest() -> None:
    """Порт и путь метрик воркера совпадают с тем, что опрашивает kubelet.

    У воркера нет HTTP-API, и проба живости идёт на `/metrics`. Разойдясь с
    настройкой, она даёт не «метрик нет», а бесконечный перезапуск пода.
    """
    data = _config_data()
    worker = next(
        item
        for item in _of_kind("Deployment")
        if item["metadata"]["labels"][NAME_LABEL] == "worker"
    )
    container = worker["spec"]["template"]["spec"]["containers"][0]
    ports = {port["name"]: port["containerPort"] for port in container["ports"]}

    assert ports["metrics"] == int(data["WORKER_METRICS_PORT"])
    assert container["livenessProbe"]["httpGet"]["path"] == data["METRICS_PATH"]


# --- Объявление адреса шлюза ------------------------------------------------------------- #


def _cluster_objects() -> dict[str, dict[str, Any]]:
    """Кластерные объекты Cilium: они применяются отдельно от kustomize."""
    path = K8S / "cluster" / "l2-announcements.yaml"
    documents = [item for item in yaml.safe_load_all(path.read_text(encoding="utf-8")) if item]
    return {item["kind"]: item for item in documents}


def test_address_pool_and_announcement_select_the_same_services() -> None:
    """Пул адресов и политика объявления отбирают одно и то же.

    Разойдясь, они дают отказ, по которому причину не видно: адрес выдан и
    показан в `kubectl get svc`, а на ARP-запрос о нём никто не отвечает.
    """
    objects = _cluster_objects()
    pool = objects["CiliumLoadBalancerIPPool"]["spec"]["serviceSelector"]
    policy = objects["CiliumL2AnnouncementPolicy"]["spec"]["serviceSelector"]

    assert pool == policy
    assert pool["matchLabels"]["io.kubernetes.service.namespace"] == KUSTOMIZATION["namespace"]


def test_announcement_covers_every_node() -> None:
    """Узлы не отбираются.

    Пример из документации Cilium исключает узлы с ролью control-plane. На
    одноузловом k3s это единственный узел: скопированный отбор оставил бы
    адрес, который некому объявить.
    """
    policy = _cluster_objects()["CiliumL2AnnouncementPolicy"]["spec"]

    assert policy["nodeSelector"] == {}
    assert policy["loadBalancerIPs"] is True


def test_cluster_objects_are_not_part_of_the_kustomization() -> None:
    """Кластерные объекты собираются отдельно.

    Преобразование `namespace` к ним неприменимо, а проставленное поле
    `metadata.namespace` у кластерного объекта API игнорирует — написанное и
    действующее разошлись бы молча.
    """
    listed = set(KUSTOMIZATION["resources"])
    objects = _cluster_objects().values()

    assert "cluster/l2-announcements.yaml" not in listed
    assert all("namespace" not in item["metadata"] for item in objects)


def test_frontend_serves_static_only() -> None:
    """nginx фронтенда ничего не проксирует и слушает свой порт.

    В образе записано имя бэкенда из compose. nginx резолвит имя из
    `proxy_pass` при разборе конфигурации и, не найдя его, отказывается
    стартовать — под не поднимается вовсе, а по пробе готовности видно только,
    что она не прошла. В кластере `/api` направляет шлюз, и ходить из фронтенда
    в бэкенд не разрешает политика `app-egress`.
    """
    config = next(
        item
        for item in _of_kind("ConfigMap")
        if item["metadata"]["name"] == "helpdesk-frontend-nginx"
    )
    # Комментарии отбрасываются: слово `proxy_pass` стоит в объяснении того,
    # почему его здесь нет.
    nginx = "\n".join(
        line
        for line in config["data"]["default.conf"].splitlines()
        if not line.lstrip().startswith("#")
    )
    frontend = next(
        item
        for item in _of_kind("Deployment")
        if item["metadata"]["labels"][NAME_LABEL] == "frontend"
    )
    container = frontend["spec"]["template"]["spec"]["containers"][0]

    assert "proxy_pass" not in nginx
    assert f"listen {container['ports'][0]['containerPort']};" in nginx


def test_secret_example_lists_every_credential() -> None:
    """Каждая настройка типа `SecretStr` перечислена в образце.

    Образец — единственный список того, что придётся положить в Secret.
    Настройка, добавленная в модель и забытая здесь, уедет в ConfigMap первым
    же, кто станет включать функцию: там имя переменной хотя бы видно.
    """
    credentials = {
        name
        for name, field in Settings.model_fields.items()
        if SecretStr is field.annotation or SecretStr in get_args(field.annotation)
    }
    missing = sorted(credentials - set(_secret_example()))

    assert missing == [], f"нет в 11-secret.example.yaml: {missing}"
