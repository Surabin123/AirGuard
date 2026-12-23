#!/bin/sh
set -eu

alembic upgrade head
python -m app.bootstrap_admin
exec uvicorn app.main:app --host 0.0.0.0 --port "${PORT:-8001}" --no-access-log
