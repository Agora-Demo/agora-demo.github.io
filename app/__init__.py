"""Application factory."""

from __future__ import annotations

import logging
import os
import sys
from datetime import datetime

from flask import Flask, render_template

from .config import Config
from .extensions import csrf, db, login_manager, migrate

__all__ = ["create_app"]

# Pages load Archivo from Google Fonts; everything else is same-origin.
CONTENT_SECURITY_POLICY = "; ".join(
    [
        "default-src 'self'",
        "img-src 'self' data:",
        "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com",
        "font-src 'self' https://fonts.gstatic.com",
        "script-src 'self'",
        "connect-src 'self'",
        "frame-ancestors 'none'",
        "base-uri 'self'",
        "form-action 'self'",
    ]
)


def create_app(config_object: type[Config] | None = None) -> Flask:
    try:
        from dotenv import load_dotenv

        load_dotenv()
    except ImportError:  # pragma: no cover - dotenv is a dev convenience
        pass

    app = Flask(__name__)
    app.config.from_object(config_object or Config)

    _configure_logging(app)

    db.init_app(app)
    migrate.init_app(app, db)
    csrf.init_app(app)
    login_manager.init_app(app)

    from .blueprints.admin import admin_bp
    from .blueprints.auth import auth_bp
    from .blueprints.public import public_bp

    app.register_blueprint(public_bp)
    app.register_blueprint(auth_bp, url_prefix="/admin")
    app.register_blueprint(admin_bp, url_prefix="/admin")

    from . import cli

    cli.register(app)

    _register_template_helpers(app)
    _register_error_handlers(app)

    @app.after_request
    def set_security_headers(response):
        # The media route sets its own, stricter policy.
        response.headers.setdefault("Content-Security-Policy", CONTENT_SECURITY_POLICY)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        return response

    return app


def _configure_logging(app: Flask) -> None:
    """stdout only — Atlasflow collects the stream, there is nowhere to write files."""
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter("[%(asctime)s] %(levelname)s in %(module)s: %(message)s"))
    level = logging.DEBUG if app.debug else logging.INFO
    app.logger.handlers = [handler]
    app.logger.setLevel(level)
    if not app.debug:
        logging.getLogger("werkzeug").setLevel(logging.WARNING)


def _register_template_helpers(app: Flask) -> None:
    from .models import ROLE_LABELS, STATUS_LABELS

    @app.template_filter("datefmt")
    def datefmt(value: datetime | None, fmt: str = "%d %b %Y") -> str:
        return value.strftime(fmt) if value else ""

    @app.template_filter("isoformat")
    def isoformat(value: datetime | None) -> str:
        return value.isoformat() if value else ""

    @app.template_global("page_url")
    def page_url(page: int) -> str:
        """Current URL with a different page number, keeping every other filter."""
        from flask import request, url_for

        args = request.args.to_dict()
        args.update(request.view_args or {})
        args["page"] = page
        return url_for(request.endpoint, **args)

    @app.context_processor
    def inject_globals():
        from .blueprints.public.routes import site_navigation

        return {
            "site_name": app.config["SITE_NAME"],
            "site_tagline": app.config["SITE_TAGLINE"],
            "site_url": app.config["SITE_URL"],
            "current_year": datetime.now().year,
            "nav_items": site_navigation(),
            "status_labels": STATUS_LABELS,
            "role_labels": ROLE_LABELS,
        }


def _register_error_handlers(app: Flask) -> None:
    @app.errorhandler(404)
    def not_found(error):
        return render_template("public/404.html"), 404

    @app.errorhandler(403)
    def forbidden(error):
        return render_template("public/403.html"), 403

    @app.errorhandler(413)
    def too_large(error):
        limit = app.config["MAX_UPLOAD_MB"]
        return render_template("public/413.html", limit=limit), 413

    @app.errorhandler(500)
    def server_error(error):  # pragma: no cover - exercised only on real failures
        app.logger.exception("Unhandled error")
        db.session.rollback()
        return render_template("public/500.html"), 500
