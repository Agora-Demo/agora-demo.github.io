from __future__ import annotations

import io

import pytest
from PIL import Image

from app import create_app
from app.config import TestConfig
from app.extensions import db as _db
from app.models import ROLE_ADMIN, ROLE_AUTHOR, ROLE_EDITOR, User


@pytest.fixture
def app():
    application = create_app(TestConfig)
    with application.app_context():
        _db.create_all()
        yield application
        _db.session.remove()
        _db.drop_all()


@pytest.fixture
def client(app):
    return app.test_client()


@pytest.fixture
def db(app):
    return _db


def make_user(email: str, name: str, role: str, password: str = "correct-horse-battery", active: bool = True) -> User:
    user = User(email=email, name=name, role=role, active=active)
    user.set_password(password)
    _db.session.add(user)
    _db.session.commit()
    return user


@pytest.fixture
def admin(app):
    return make_user("admin@agora.test", "Ada Admin", ROLE_ADMIN)


@pytest.fixture
def editor(app):
    return make_user("editor@agora.test", "Eli Editor", ROLE_EDITOR)


@pytest.fixture
def author(app):
    return make_user("author@agora.test", "Ari Author", ROLE_AUTHOR)


@pytest.fixture
def login(client):
    def _login(user, password="correct-horse-battery"):
        return client.post(
            "/admin/login",
            data={"email": user.email, "password": password},
            follow_redirects=True,
        )

    return _login


def png_bytes(width: int = 1200, height: int = 800, color: str = "#003399") -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (width, height), color).save(buffer, "PNG")
    return buffer.getvalue()
