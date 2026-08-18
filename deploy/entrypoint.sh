#!/bin/sh
# Container entrypoint.
#
# Atlasflow has no documented one-off exec, so schema migrations run here,
# before the server starts. The previous deployment keeps serving until this
# one passes its health check, which means old and new code overlap during a
# rollout: migrations must stay backward compatible (expand → deploy →
# contract). See plans/assembly-flask-rewrite.md §6.
set -eu

echo "Running database migrations..."
flask db upgrade

if [ -n "${SEED_ADMIN_EMAIL:-}" ]; then
  echo "Ensuring the seed admin exists..."
  flask seed-admin || echo "seed-admin skipped"
fi

echo "Starting gunicorn on port ${PORT:-3000}..."
exec gunicorn \
  --bind "0.0.0.0:${PORT:-3000}" \
  --workers "${WEB_CONCURRENCY:-2}" \
  --threads "${WEB_THREADS:-4}" \
  --timeout 60 \
  --graceful-timeout 30 \
  --access-logfile - \
  --error-logfile - \
  wsgi:app
