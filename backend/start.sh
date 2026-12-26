#!/bin/sh
# Run database migrations, then start the API on $PORT (default 8000).
set -e
python -m alembic upgrade head
exec python -m uvicorn app.main:app --host 0.0.0.0 --port "${PORT:-8000}"
