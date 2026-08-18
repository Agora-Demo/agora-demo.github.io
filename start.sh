#!/usr/bin/env bash
#
# Start Agora locally, from nothing.
#
# Creates the virtualenv, installs dependencies, brings up Postgres, applies
# migrations, ensures an admin account exists, and runs the server.
# Safe to run repeatedly — every step is skipped if it is already done.
#
#   ./start.sh              development server with autoreload
#   ./start.sh --prod       gunicorn, as the container runs it
#   ./start.sh --fresh      wipe the database and start over
#   ./start.sh --stop       stop the server's Postgres container
#
set -euo pipefail

cd "$(dirname "$0")"

MODE=dev
FRESH=0

while [ $# -gt 0 ]; do
  case "$1" in
    --prod)  MODE=prod ;;
    --fresh) FRESH=1 ;;
    --stop)
      docker compose stop db >/dev/null 2>&1 || true
      echo "Postgres stopped. Data is kept — use --fresh to discard it."
      exit 0 ;;
    -h|--help)
      sed -n '3,13p' "$0" | sed 's/^# \{0,1\}//'
      exit 0 ;;
    *)
      echo "Unknown option: $1  (try --help)" >&2
      exit 2 ;;
  esac
  shift
done

say() { printf '\n\033[1m%s\033[0m\n' "$*"; }
die() { printf '\n\033[31m%s\033[0m\n' "$*" >&2; exit 1; }

# --------------------------------------------------------------- environment

# .env wins over the defaults below, so a real DATABASE_URL takes over cleanly.
if [ -f .env ]; then
  say "Reading .env"
  set -a; . ./.env; set +a
fi

export FLASK_APP="${FLASK_APP:-wsgi.py}"
export DATABASE_URL="${DATABASE_URL:-postgresql+psycopg://agora:agora@localhost:5432/agora}"
export SECRET_KEY="${SECRET_KEY:-dev-only-change-me}"
export PORT="${PORT:-3000}"
export SITE_URL="${SITE_URL:-http://localhost:$PORT}"
export SEED_ADMIN_EMAIL="${SEED_ADMIN_EMAIL:-admin@agora.test}"
export SEED_ADMIN_PASSWORD="${SEED_ADMIN_PASSWORD:-assembly-dev-password}"

# Only manage Postgres ourselves when the app points at a local one.
USE_DOCKER_DB=0
case "$DATABASE_URL" in
  *@localhost:5432/*|*@127.0.0.1:5432/*) USE_DOCKER_DB=1 ;;
esac

# ------------------------------------------------------------------ python

command -v python3 >/dev/null || die "python3 is required."

if [ ! -x .venv/bin/python ]; then
  say "Creating the virtualenv"
  python3 -m venv .venv
fi

# Reinstall only when requirements.txt changed since the last successful run.
REQ_STAMP=.venv/.requirements.sha
REQ_HASH="$(shasum requirements.txt | cut -d' ' -f1)"
if [ ! -f "$REQ_STAMP" ] || [ "$REQ_HASH" != "$(cat "$REQ_STAMP")" ]; then
  say "Installing Python dependencies"
  .venv/bin/pip install --quiet --upgrade pip
  .venv/bin/pip install --quiet -r requirements.txt
  echo "$REQ_HASH" > "$REQ_STAMP"
fi

FLASK=.venv/bin/flask

# ---------------------------------------------------------------- database

if [ "$USE_DOCKER_DB" -eq 1 ]; then
  command -v docker >/dev/null || die "Docker is required for the local database.
Either install Docker, or set DATABASE_URL in .env to a Postgres you already run."

  if ! docker info >/dev/null 2>&1; then
    if [ "$(uname)" = Darwin ]; then
      die "Docker is installed but not running. Start it with:  open -a Docker
Then run this again. (Or point DATABASE_URL in .env at another Postgres.)"
    fi
    die "Docker is installed but its daemon is not running. Start it and try again."
  fi

  if [ "$FRESH" -eq 1 ]; then
    say "Discarding the local database"
    docker compose down -v >/dev/null 2>&1 || true
  fi

  say "Starting Postgres"
  docker compose up -d --wait db >/dev/null 2>&1 || docker compose up -d db >/dev/null

  printf 'Waiting for Postgres'
  for _ in $(seq 1 60); do
    if docker compose exec -T db pg_isready -U agora >/dev/null 2>&1; then
      printf ' ready\n'; break
    fi
    printf '.'; sleep 1
  done
  docker compose exec -T db pg_isready -U agora >/dev/null 2>&1 \
    || die "Postgres did not come up. Check: docker compose logs db"
else
  say "Using the database from DATABASE_URL (not managed by this script)"
fi

# ------------------------------------------------------------------ assets

# app.css is committed, so this only matters after editing templates or tokens.
if [ ! -s app/static/css/app.css ]; then
  if command -v npm >/dev/null; then
    say "Building the stylesheet"
    npm install --silent && npm run build --silent
  else
    die "app/static/css/app.css is missing and npm is not installed.
Install Node, or restore the file with: git checkout app/static/css/app.css"
  fi
fi

# ------------------------------------------------------------------ schema

say "Applying migrations"
$FLASK db upgrade

say "Ensuring an admin account exists"
$FLASK seed-admin

# Only offered when the Jekyll posts are still around (they are removed after
# the first import).
if [ -d _posts ]; then
  say "Importing Jekyll posts"
  $FLASK import-jekyll --path _posts || true
fi

# ------------------------------------------------------------------- serve

# A stale server from an earlier run gives a confusing "address already in use"
# after all the setup work has been done, so check before printing success.
if command -v lsof >/dev/null && lsof -ti ":$PORT" >/dev/null 2>&1; then
  die "Port $PORT is already in use — probably a server from an earlier run.
Stop it with:  lsof -ti :$PORT | xargs kill
Or start on another port:  PORT=3001 ./start.sh"
fi

cat <<BANNER

  Agora is starting.

  Site      $SITE_URL
  Backend   $SITE_URL/admin/login
  Sign in   $SEED_ADMIN_EMAIL / $SEED_ADMIN_PASSWORD

  Stop with Ctrl-C. The database keeps running: ./start.sh --stop

BANNER

if [ "$MODE" = prod ]; then
  exec .venv/bin/gunicorn \
    --bind "0.0.0.0:$PORT" \
    --workers "${WEB_CONCURRENCY:-2}" \
    --threads "${WEB_THREADS:-4}" \
    --access-logfile - --error-logfile - \
    wsgi:app
else
  exec $FLASK run --host 0.0.0.0 --port "$PORT" --debug
fi
