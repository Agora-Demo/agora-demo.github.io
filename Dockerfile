# syntax=docker/dockerfile:1
#
# Production image for Atlasflow.
# On Atlasflow a Dockerfile is the entire build definition, so everything the
# app needs is here. Stage 1 builds the front-end assets, stage 2 runs Python.
# See plans/assembly-flask-rewrite.md §1 and §6.

# ---------------------------------------------------------------------------
# Stage 1 — assets: compile Tailwind, vendor the pinned Chart.js bundle
# ---------------------------------------------------------------------------
FROM node:20-alpine AS assets

WORKDIR /build

COPY package.json package-lock.json ./
RUN npm ci

# Tailwind scans these for the classes actually used.
COPY tailwind/ ./tailwind/
COPY app/templates/ ./app/templates/
COPY app/static/js/ ./app/static/js/
COPY app/ ./app/

RUN mkdir -p app/static/css app/static/vendor && npm run build

# ---------------------------------------------------------------------------
# Stage 2 — runtime
# ---------------------------------------------------------------------------
FROM python:3.12-slim AS runtime

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    FLASK_APP=wsgi.py \
    PORT=3000

WORKDIR /app

# psycopg[binary] and Pillow ship wheels, so no compiler is needed at runtime.
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY app/ ./app/
COPY migrations/ ./migrations/
COPY scripts/ ./scripts/
COPY wsgi.py deploy/entrypoint.sh ./

# Built assets replace whatever the source tree carried.
COPY --from=assets /build/app/static/css/app.css ./app/static/css/app.css
COPY --from=assets /build/app/static/vendor/chart.umd.js ./app/static/vendor/chart.umd.js

RUN chmod +x entrypoint.sh \
    && adduser --disabled-password --gecos "" --uid 10001 agora \
    && chown -R agora:agora /app
USER agora

# Documentation only — Atlasflow routes to $PORT.
EXPOSE 3000

# Health check parity with the platform probe (any 2xx within 5s counts).
HEALTHCHECK --interval=15s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import os,urllib.request;urllib.request.urlopen('http://127.0.0.1:'+os.environ.get('PORT','3000')+'/healthz').read()"

CMD ["./entrypoint.sh"]
