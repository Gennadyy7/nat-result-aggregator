#!/bin/sh

# Миграции схемы main DB выполняет только основной сервис (nat_request_intake).
# Агрегатор не управляет схемой (SSOT), поэтому alembic здесь не запускается.

echo "Starting app..."
exec python -m app.main