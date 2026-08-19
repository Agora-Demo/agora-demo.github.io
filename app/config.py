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

    # --- PDF import -------------------------------------------------------
    # Turning a PDF into Markdown, one page at a time, through LiteLLM.
    # Unset LITELLM_MODEL disables the feature and says so in the editor.
    LITELLM_MODEL = os.environ.get("LITELLM_MODEL", "").strip()
    LITELLM_API_BASE = os.environ.get("LITELLM_API_BASE", "").strip() or None
    LITELLM_API_KEY = os.environ.get("LITELLM_API_KEY", "").strip() or None
    LITELLM_MAX_TOKENS = int(os.environ.get("LITELLM_MAX_TOKENS", "4096"))
    # Retried with this much room when a page still comes back cut off. Kept
    # modest because many endpoints refuse a budget larger than their context.
    LITELLM_MAX_TOKENS_CEILING = int(os.environ.get("LITELLM_MAX_TOKENS_CEILING", "8192"))
    LITELLM_TIMEOUT = int(os.environ.get("LITELLM_TIMEOUT", "120"))
    # Reasoning models spend the same output budget on thinking, which can leave
    # nothing for a dense page. "auto" works it out from the first page that runs
    # short; "1" always asks for no thinking; "0" never does.
    LITELLM_DISABLE_THINKING = {
        "1": True, "true": True, "yes": True,
        "0": False, "false": False, "no": False,
    }.get(os.environ.get("LITELLM_DISABLE_THINKING", "auto").strip().lower(), "auto")
    # Send each page as an image (best fidelity, needs a vision model). Falls
    # back to the extracted text automatically when a page has no image or the
    # model rejects images.
    PDF_IMPORT_VISION = os.environ.get("PDF_IMPORT_VISION", "1") not in ("0", "false", "no")
    PDF_IMPORT_MAX_PAGES = int(os.environ.get("PDF_IMPORT_MAX_PAGES", "30"))
    PDF_IMPORT_MAX_MB = int(os.environ.get("PDF_IMPORT_MAX_MB", "25"))
    # A job whose worker died is not left running forever.
    PDF_IMPORT_STALE_MINUTES = int(os.environ.get("PDF_IMPORT_STALE_MINUTES", "15"))

    # Leave headroom above the largest upload for the rest of the multipart body.
    MAX_CONTENT_LENGTH = (max(MAX_UPLOAD_MB, PDF_IMPORT_MAX_MB) + 1) * 1024 * 1024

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
