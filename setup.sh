#!/usr/bin/env bash

#set -xeu pipefail

RED='\033[0;31m'
GREEN='\033[0;32m'
NC='\033[0m'
YELLOW='\033[0;33m'


log_info() {
    echo -e "$(date +"%Y-%m-%dT%H:%M:%S") ${GREEN}[INFO]${NC} $1"
}

log_error() {
    echo -e "$(date +"%Y-%m-%dT%H:%M:%S") ${RED}[ERROR]${NC} $1"
}

log_warn() {
    echo -e "$(date +"%Y-%m-%dT%H:%M:%S") ${YELLOW}[WARNING]${NC} $1"
}

check_error() {
  if [ $? -ne 0 ]; then
    log_error "I can't... Sorry, boss"
    exit 1
  else
    log_info "Good job"
  fi
}

helper() {
  echo "Usage: $0 for Helpdesk-Tracker"
  echo "Options:"
  echo "  -b,  --build                Build frontend and backend."
  echo "  -h,  --help                 Show this help."
  exit 0
}

case $1 in
--build | -b)
  case $2 in
  --version | -v)
    if [ -z $3 ]; then
      log_error "Need version argument"
      exit 1
    fi
    log_info "Build frontend"
    docker build -f Dockerfile_frontend -t gitlab.abdullin.lab:5050/mpei/helpdesk-tracker/frontend:$3 . --no-cache
    check_error
    log_info "Build backend"
    docker build -t gitlab.abdullin.lab:5050/mpei/helpdesk-tracker/backend:$3 .
    check_error
    ;;
  esac
  ;;
--help | -h)
  helper
  ;;
--start | -s)
  docker compose up
  ;;
--install | -i)
  docker compose up
  sleep 5
  docker exec helpdesk-tracker-backend -- alembic -c app/alembic.ini revision -m "init schema" --autogenerate
  check_error
  docker exec helpdesk-tracker-backend -- alembic -c app/alembic.ini upgrade head
  check_error
  log_info "Need to execute seed.sql for finally install"
  log_info "Please do:
  psql -h localhost -U helpdesk -d helpdesk -f migrate.sql"
  ;;
--stop)
  docker compose down
  ;;
*)
  helper
  ;;
esac