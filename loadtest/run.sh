#!/usr/bin/env bash
# Нагрузочное тестирование на Docker одной командой:
#   ./loadtest/run.sh            — одна реплика API
#   REPLICAS=2 ./loadtest/run.sh — две реплики, как в манифестах k8s
# Результаты: loadtest/results/<дата>/ (сводка k6, сырые замеры, docker stats).
set -euo pipefail
cd "$(dirname "$0")/.."

REPLICAS="${REPLICAS:-1}"
SEED_TICKETS="${SEED_TICKETS:-5000}"
PROJECT=helpdesk-loadtest
STAMP="$(date +%Y%m%d-%H%M%S)-r${REPLICAS}"
OUT="loadtest/results/$STAMP"
mkdir -p "$OUT"

# Окружение стенда: свой секрет и свой пароль базы, рабочий .env не трогаем.
ENV_FILE=loadtest/.env.loadtest
if [ ! -f "$ENV_FILE" ]; then
  grep -vE '^\s*#|^\s*$' .env.example > "$ENV_FILE"
  SECRET="$(python3 -c 'import secrets;print(secrets.token_urlsafe(48))')"
  PGPASS="$(python3 -c 'import secrets;print(secrets.token_hex(16))')"
  sed -i.bak -e "s|^JWT_SECRET=.*|JWT_SECRET=$SECRET|" \
             -e "s|^POSTGRES_PASSWORD=.*|POSTGRES_PASSWORD=$PGPASS|" \
             -e 's|^SMTP_FROM_NAME=.*|SMTP_FROM_NAME="Служба поддержки"|' "$ENV_FILE"
  rm -f "$ENV_FILE.bak"
fi
DC=(docker compose -p "$PROJECT" --env-file "$ENV_FILE" -f docker-compose.yaml -f loadtest/compose.loadtest.yaml)

echo "== Сборка и запуск стенда (реплик API: $REPLICAS)"
"${DC[@]}" up -d --build --scale helpdesk-tracker-backend="$REPLICAS" \
  postgres valkey migrations helpdesk-tracker-backend helpdesk-tracker-worker

echo "== Учётные записи и наполнение"
"${DC[@]}" run --rm k6 run -q loadtest/prepare.js
"${DC[@]}" exec -T helpdesk-tracker-backend helpdesk create-admin loadtest-admin@example.com
EXISTING="$("${DC[@]}" exec -T postgres psql -U helpdesk -d helpdesk -tAc 'SELECT count(*) FROM tickets')"
if [ "$EXISTING" -lt "$SEED_TICKETS" ]; then
  "${DC[@]}" run --rm -e SEED_TICKETS=$((SEED_TICKETS - EXISTING)) k6 run -q loadtest/seed.js
fi

echo "== Нагрузка (около 13 минут)"
( while true; do
    date +%T >> "$OUT/docker-stats.txt"
    docker stats --no-stream --format '{{.Name}};{{.CPUPerc}};{{.MemUsage}}' \
      $(docker ps -q --filter "label=com.docker.compose.project=$PROJECT") >> "$OUT/docker-stats.txt" 2>/dev/null || true
    sleep 10
  done ) & STATS_PID=$!
"${DC[@]}" run --rm -e RESULTS_DIR="/work/$OUT" k6 run --out csv="/work/$OUT/raw.csv" loadtest/load.js \
  | tee "$OUT/k6.txt" || true
kill "$STATS_PID" 2>/dev/null || true

{ echo "реплик API: $REPLICAS"; docker version --format 'docker {{.Server.Version}}';
  uname -a; sysctl -n machdep.cpu.brand_string 2>/dev/null || true;
  sysctl -n hw.ncpu 2>/dev/null || nproc; } > "$OUT/environment.txt"

echo "== Готово: $OUT"
echo "Остановить стенд: docker compose -p $PROJECT down      (с данными: down -v)"
