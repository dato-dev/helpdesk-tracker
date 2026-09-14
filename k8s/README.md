# Развёртывание в k3s

Манифесты приложения. Обоснование решений —
[ADR-0019](../docs/adr/0019-kubernetes-on-k3s.md).

```
00-namespace.yaml         пространство имён и профиль безопасности подов
01-serviceaccounts.yaml   учётная запись на каждый компонент
10-config.yaml            несекретные настройки
11-secret.example.yaml    ОБРАЗЕЦ секретов — в кластер не применяется
20-postgres.yaml          StatefulSet базы, том, headless-сервис
21-valkey.yaml            StatefulSet Valkey
30-migrations.yaml        Job миграций схемы
40-backend.yaml           API: Deployment, Service, PDB, HPA
41-worker.yaml            фоновые задачи: одна реплика
42-frontend.yaml          статика: Deployment, Service, PDB, HPA
50-gateway.yaml           Gateway API на Cilium и маршруты
cluster/                  кластерные объекты: пул адресов и объявление L2
60-networkpolicies.yaml   CiliumNetworkPolicy: запрет по умолчанию и разрешения
```

## Что должно быть в кластере заранее

1. **k3s без своего ingress и без kube-proxy**, если Cilium заменяет их:

   ```sh
   curl -sfL https://get.k3s.io | sh -s - \
     --flannel-backend=none --disable-network-policy --disable=traefik
   ```

   `--disable-network-policy` обязателен: встроенный контроллер политик k3s и
   Cilium иначе применяют правила одновременно и мешают друг другу.

2. **CRD Gateway API** — Cilium их не ставит:

   ```sh
   kubectl apply -f https://github.com/kubernetes-sigs/gateway-api/releases/download/v1.2.1/standard-install.yaml
   ```

3. **Cilium с Gateway API, заменой kube-proxy и объявлением адресов L2**:

   ```sh
   helm install cilium cilium/cilium --namespace kube-system \
     --set kubeProxyReplacement=true \
     --set gatewayAPI.enabled=true \
     --set l2announcements.enabled=true \
     --set k8sClientRateLimit.qps=10 --set k8sClientRateLimit.burst=20 \
     --set k8sServiceHost=<адрес API> --set k8sServicePort=6443
   ```

   Замена kube-proxy для объявления адресов обязательна — без неё оно не
   работает вовсе. Ограничение запросов к API поднято намеренно: объявление
   держится на аренде `coordination.k8s.io`, которая продлевается каждые
   несколько секунд, и умолчания в 5 запросов в секунду хватает ровно до
   момента, когда аренда не продлилась и адрес уехал на другой узел.

4. **Пул адресов и политика объявления** — объекты кластерные и потому
   применяются отдельно от `kubectl apply -k`:

   ```sh
   kubectl apply -f k8s/cluster/l2-announcements.yaml
   ```

   Диапазон (192.168.1.250–192.168.1.252) и регулярное выражение для имени
   сетевого интерфейса заданы в самом файле — проверьте, что диапазон **вне**
   области раздачи DHCP, а выражение совпадает с именем интерфейса узла
   (`ip -br link`).

5. **cert-manager** (или сертификат, положенный руками) — шлюз ждёт Secret
   `helpdesk-tls` в пространстве имён `helpdesk`.

Пространство имён `monitoring` с Prometheus — необязательно: без него метрики
просто никто не забирает, приложение работает.

## Установка

```sh
# 1. Секреты. В репозитории их нет и быть не должно.
kubectl create namespace helpdesk

# Пароль шестнадцатеричный, а не base64: он идёт внутрь DATABASE_URL, а `+` и
# `/` из base64 в строке подключения значат не себя. Значение одно на обе
# переменные — иначе база заведётся с одним паролем, приложение придёт с
# другим, и падать будет только приложение.
PGPASS=$(openssl rand -hex 24)
kubectl -n helpdesk create secret generic helpdesk-secrets \
  --from-literal=POSTGRES_PASSWORD="$PGPASS" \
  --from-literal=JWT_SECRET="$(openssl rand -base64 48)" \
  --from-literal=DATABASE_URL="postgresql+psycopg://helpdesk:$PGPASS@helpdesk-postgres:5432/helpdesk"
unset PGPASS

# 2. Всё остальное.
kubectl apply -k k8s/

# 3. Первый администратор (регистрация через API выдаёт только роль user).
# Ключи -it обязательны: пароль запрашивается через getpass, которому нужен
# терминал. Без них команда падает с EOFError, ничего не создав.
kubectl -n helpdesk exec -it deploy/helpdesk-backend -- helpdesk create-admin admin@example.org
```

Адрес системы задаётся в двух местах и должен совпадать: `PUBLIC_BASE_URL` и
`CORS_ALLOW_ORIGINS` в `10-config.yaml`, `hostname` в `50-gateway.yaml`.

## Настройки

Настройки делятся на два объекта, и граница между ними — не «важное и
неважное», а «кто это увидит»:

- **`10-config.yaml`** — адреса, имена и числа, которые читает всякий, у кого
  есть доступ к пространству имён;
- **Secret** — пароли, ключи и строки подключения с учётными данными.

В `ConfigMap` перечислено не всё. Почти у каждой настройки есть значение по
умолчанию в `Settings` (`app/core/config.py`), и копия этих значений в манифесте
начала бы расходиться с оригиналом. Поэтому там лежит то, что решает установка:
адреса, значения, связанные с самими манифестами (порт метрик воркера, размер
пула против `max_connections`), и выключатели необязательных функций — пустой
строкой, чтобы включающий видел имя переменной.

Любая настройка из [`.env.example`](../.env.example) — полного списка с
пояснениями — добавляется в тот же `ConfigMap` по мере надобности: приложение
читает переменные окружения одинаково, откуда бы они ни пришли. Имя обязано
совпадать с полем `Settings`: модель объявлена с `extra="forbid"`, и опечатка
роняет не настройку, а старт всех подов. Это сверяет `make k8s-check`.

В `envFrom` Secret идёт вторым и перекрывает одноимённый ключ `ConfigMap`:
значение, ставшее секретом, переносится туда без правки `10-config.yaml`.

Необязательные ключи (почта, Telegram, внешние модели, прокси) добавляются по
мере включения функций: пустое значение и отсутствие ключа приложение понимает
одинаково — функция выключена.

## Обновление версии

Тег задаётся один раз — преобразованием `images` в `kustomization.yaml`:

```sh
sed -i 's/newTag: v2.2.0/newTag: v2.3.0/' k8s/kustomization.yaml
kubectl apply -k k8s/
```

**Миграции при этом придётся пересоздать.** Job в Kubernetes неизменяем:
повторное применение с другим образом отвергается. Это свойство объекта, а не
недосмотр манифеста:

```sh
kubectl -n helpdesk delete job helpdesk-migrations --ignore-not-found
kubectl apply -k k8s/
kubectl -n helpdesk wait --for=condition=complete job/helpdesk-migrations --timeout=300s
```

Порядок «сначала миграции, потом выкатка» задаёт человек или конвейер. Миграции
вынесены в Job, а не в init-контейнер, именно поэтому: init-контейнер означал бы
столько одновременных попыток применить ревизию, сколько реплик, а Alembic
блокировки не берёт.

## Проверка манифестов

```sh
make k8s-check
```

Собирает kustomize, прогоняет проверки структуры (`tests/unit/test_k8s_manifests.py`)
и checkov. Кластер для этого не нужен.

Проверка «каждая нагрузка накрыта сетевой политикой» живёт в тестах, а не в
checkov: тот ищет `NetworkPolicy` из `networking.k8s.io` и про
`CiliumNetworkPolicy` не знает.

## Что здесь осознанно не так, как в бою

- **`storageClassName: local-path`.** Штатный класс k3s привязывает том к узлу:
  под, уехавший на другой узел, своих данных там не найдёт. Узел с томом —
  единственная точка отказа. В бою сюда ставится сетевое хранилище, и это
  единственное место правки.
- **База в кластере.** Управляемая СУБД надёжнее, но делает установку
  невоспроизводимой без учётной записи у провайдера.
- **Резервных копий нет.** `pg_dump` по расписанию — отдельная задача; том
  переживает пересоздание пода, но не потерю узла.
