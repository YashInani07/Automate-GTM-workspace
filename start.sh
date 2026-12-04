#!/bin/sh
# Single-container entrypoint (used on Render's free tier).
# Locally, docker-compose runs web / worker / beat as separate services instead.
set -e

echo "Running database migrations..."
alembic upgrade head

echo "Starting Celery worker with embedded beat scheduler..."
celery -A app.worker.celery_app worker --beat --schedule /tmp/celerybeat-schedule --loglevel=info --concurrency=2 &

echo "Starting API server..."
exec uvicorn app.main:app --host 0.0.0.0 --port "${PORT:-8000}"
