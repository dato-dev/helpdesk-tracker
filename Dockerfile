# syntax=docker/dockerfile:1.7
#
# Сборка backend. Полноценная закалка образа (distroless, read-only rootfs,
# HEALTHCHECK) относится к milestone M9 (OPS-02); здесь закрыто то, что входит
# в M1: Python 3.14, установка через uv по локу и запуск не от root.

FROM python:3.14-slim-trixie AS builder

# uv копируется из официального образа: так версия зафиксирована и не зависит
# от состояния PyPI на момент сборки (QA-04, ранее здесь был `pip install -U pip`).
COPY --from=ghcr.io/astral-sh/uv:0.11.25 /uv /usr/local/bin/uv

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never

WORKDIR /srv

# Зависимости ставятся отдельным слоем до копирования исходников: правка кода
# не инвалидирует кэш установки пакетов.
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-install-project

COPY app ./app
COPY README.md LICENSE ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev


FROM python:3.14-slim-trixie AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/srv/.venv/bin:$PATH"

# Непривилегированный пользователь: раньше контейнер работал от root (OPS-02).
RUN groupadd --system --gid 10001 helpdesk \
    && useradd --system --uid 10001 --gid helpdesk --no-create-home helpdesk

WORKDIR /srv

COPY --from=builder --chown=root:root /srv/.venv /srv/.venv
COPY --chown=root:root app ./app

USER 10001:10001

EXPOSE 8000

# Проба в образе, а не только в docker-compose: `docker run` и Kubernetes
# compose-файл не читают, и без неё оркестратор не отличит запущенный процесс
# от готового обслуживать запросы. curl и wget в slim-образе нет, поэтому
# используется интерпретатор, который здесь есть по определению.
HEALTHCHECK --interval=15s --timeout=5s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health/ready', timeout=3).status == 200 else 1)"]

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
