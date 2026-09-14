# Makefile for building and running the helpdesk-tracker application
#
# Цели проверок повторяют то, что выполняет CI (.github/workflows/ci.yml).
# Расхождение между `make check` и конвейером — ошибка: правьте оба места.
#
# Подсказка по целям: make help

.DEFAULT_GOAL := help

.PHONY: help lint fmt fix types test test-fast test-cov openapi openapi-check \
        security k8s-check check front-lint front-test front-build front check-all \
        build-backend build-frontend build-all build-all-macos run-all stop-all devsecops

# --------------------------------------------------------------- проверки ---

lint: ## ruff: правила и форматирование (как в CI, без изменения файлов)
	uv run ruff check .
	uv run ruff format --check .

fix: ## ruff: исправить, что исправимо, и отформатировать
	uv run ruff check --fix .
	uv run ruff format .

fmt: fix ## синоним fix

types: ## mypy --strict по app и tests
	uv run mypy app tests

test-fast: ## pytest без интеграционных: не нужен Docker
	uv run pytest -m 'not integration'

test: ## pytest целиком, включая интеграционные (нужен запущенный Docker)
	uv run pytest

test-cov: ## pytest с отчётом о покрытии, как в CI
	uv run pytest --cov=app --cov-report=term-missing

openapi-check: ## схема OpenAPI не разошлась с кодом
	@uv run helpdesk export-openapi /tmp/openapi.current.json >/dev/null
	@if ! diff -q web/openapi.json /tmp/openapi.current.json >/dev/null; then \
		echo "Схема разошлась с кодом. Выполните: make openapi"; \
		diff -u web/openapi.json /tmp/openapi.current.json | head -40; \
		exit 1; \
	fi
	@echo "Схема OpenAPI совпадает"

openapi: ## перевыгрузить схему и перегенерировать клиент фронтенда
	uv run helpdesk export-openapi web/openapi.json
	pnpm --dir web api:generate

security: ## bandit: падает начиная с severity medium, как в CI
	uv run bandit -c pyproject.toml -r app --severity-level medium

# -------------------------------------------------------------- фронтенд ---

front-lint: ## eslint и tsc
	pnpm --dir web lint
	pnpm --dir web typecheck

front-test: ## vitest
	pnpm --dir web test

front-build: ## сборка фронтенда
	pnpm --dir web build

front: front-lint front-test front-build ## все проверки фронтенда

k8s-check: ## манифесты Kubernetes: сборка, структура, checkov (без кластера)
	@command -v kubectl >/dev/null && kubectl kustomize k8s >/dev/null \
		&& echo "kustomize: сборка прошла" \
		|| echo "kubectl не найден — сборка kustomize пропущена"
	uv run pytest tests/unit/test_k8s_manifests.py -q
	uvx --python 3.12 --from checkov checkov --directory . --config-file .checkov.yaml \
		--compact --quiet

# ------------------------------------------------------------------ своды ---

check: lint types test-fast openapi-check security ## backend целиком, без Docker
	@echo "Проверки backend пройдены"

check-all: lint types test openapi-check security k8s-check front ## всё, что проверяет CI
	@echo "Проверки backend и frontend пройдены"

# ------------------------------------------------------------------ сборка ---

build-backend:
	docker buildx build --platform linux/amd64 -f Dockerfile -t dato1/helpdesk-tracker-backend:$(VERSION) -t dato1/helpdesk-tracker-backend:latest --push .

build-frontend:
	docker buildx build --platform linux/amd64 -f Dockerfile_frontend -t dato1/helpdesk-tracker-frontend:$(VERSION) -t dato1/helpdesk-tracker-frontend:latest --push .

build-all: build-backend build-frontend

build-all-macos:
	docker buildx build --platform linux/arm64 -f Dockerfile -t dato1/helpdesk-tracker-backend:$(VERSION) -t dato1/helpdesk-tracker-backend:latest --push .
	docker buildx build --platform linux/arm64 -f Dockerfile_frontend -t dato1/helpdesk-tracker-frontend:$(VERSION) -t dato1/helpdesk-tracker-frontend:latest --push .

run-all:
	docker-compose up -d

stop-all:
	docker-compose down

devsecops:
	deploy/dd-push.sh

# ------------------------------------------------------------------ помощь ---

help: ## показать список целей
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) \
		| sort \
		| awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-16s\033[0m %s\n", $$1, $$2}'
