"""Environment-driven configuration.

Every setting comes from the environment so the same image runs in every
Atlasflow environment with nothing baked in. See plans/assembly-flask-rewrite.md §8.
"""

from __future__ import annotations

import os


def _normalize_database_url(url: str) -> str:
    """Managed providers hand out `postgres://`, which SQLAlchemy 2 no longer accepts."""
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://") :]
    if url.startswith("postgresql://"):
        url = "postgresql+psycopg://" + url[len("postgresql://") :]
    return url


class Config:
    SECRET_KEY = os.environ.get("SECRET_KEY", "dev-only-change-me")

    SQLALCHEMY_DATABASE_URI = _normalize_database_url(
        os.environ.get("DATABASE_URL", "postgresql+psycopg://agora:agora@localhost:5432/agora")
    )
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    # Pooled connection strings sit in front of Postgres; recycle before the
    # pooler drops idle connections, and check liveness on checkout.
    SQLALCHEMY_ENGINE_OPTIONS = {
        "pool_pre_ping": True,
        "pool_recycle": 280,
    }

    SITE_URL = os.environ.get("SITE_URL", "http://localhost:3000").rstrip("/")
    SITE_NAME = "Agora"
    SITE_TAGLINE = "Democracy is a practice."

    MAX_UPLOAD_MB = int(os.environ.get("MAX_UPLOAD_MB", "10"))
    # Leave headroom above the image cap for the rest of the multipart body.
    MAX_CONTENT_LENGTH = (MAX_UPLOAD_MB + 1) * 1024 * 1024

    # Sessions live in signed cookies: the app must stay stateless across the
    # replicas Atlasflow rolls out.
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_SECURE = os.environ.get("SITE_URL", "").startswith("https://")
    PERMANENT_SESSION_LIFETIME = 60 * 60 * 24 * 14

    ARTICLES_PER_PAGE = 12
    MEMBERS_PER_PAGE = 24

    # Failed logins allowed per email+IP inside the window, then a cooldown.
    LOGIN_MAX_ATTEMPTS = 8
    LOGIN_WINDOW_SECONDS = 15 * 60


class TestConfig(Config):
    TESTING = True
    WTF_CSRF_ENABLED = False
    SQLALCHEMY_DATABASE_URI = os.environ.get("TEST_DATABASE_URL", "sqlite+pysqlite:///:memory:")
    SQLALCHEMY_ENGINE_OPTIONS: dict = {}
    SECRET_KEY = "test-secret"
    SITE_URL = "http://localhost"
