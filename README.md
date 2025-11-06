# Helpdesk-Tracker

# Старт работы

```yaml
docker compose up
```

После установки надо перейти в веб-интерфейсы

http://ip-address:8000

Проблемы, которые сейчас есть. 

Нужно подлезть в контейнер с бэкандом и сделать создание схемы.

```bash
export PYTHONPATH=$(pwd)
alembic -c app/alembic.ini revision -m "init schema" --autogenerate
alembic -c app/alembic.ini upgrade head
```

После этого надо авторизоваться в БД и сделать: 

```bash
psql -h localhost -U helpdesk -d helpdesk -f migrate.sql
psql -h localhost -U helpdesk -d helpdesk -f seed.sql
```