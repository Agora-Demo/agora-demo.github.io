"""Session auth for the backend, with a database-backed login rate limit."""

from __future__ import annotations

from datetime import timedelta
from urllib.parse import urlparse

from flask import current_app, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required, login_user, logout_user
from flask_wtf import FlaskForm
from sqlalchemy import delete, select
from wtforms import BooleanField, PasswordField, StringField
from wtforms.validators import DataRequired, Length

from ...extensions import db
from ...models import LoginAttempt, User, count_recent_failures
from ...utils import utcnow
from . import auth_bp


class LoginForm(FlaskForm):
    email = StringField("Email", validators=[DataRequired(), Length(max=255)])
    password = PasswordField("Password", validators=[DataRequired(), Length(max=200)])
    remember = BooleanField("Stay signed in")


def _is_safe_next(target: str) -> bool:
    """Only same-site relative paths, so `next` cannot bounce users off-site."""
    if not target or target.startswith("//"):
        return False
    parsed = urlparse(target)
    return not parsed.scheme and not parsed.netloc and target.startswith("/")


@auth_bp.route("/login", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        return redirect(url_for("admin.dashboard"))

    form = LoginForm()
    if form.validate_on_submit():
        email = form.email.data.strip().lower()
        identifier = f"{email}|{request.remote_addr or '-'}"
        window_start = utcnow() - timedelta(seconds=current_app.config["LOGIN_WINDOW_SECONDS"])

        if count_recent_failures(identifier, window_start) >= current_app.config["LOGIN_MAX_ATTEMPTS"]:
            flash("Too many failed attempts. Wait a few minutes and try again.", "error")
            return render_template("auth/login.html", form=form), 429

        user = db.session.scalar(select(User).where(User.email == email))
        if user is not None and user.active and user.check_password(form.password.data):
            db.session.execute(delete(LoginAttempt).where(LoginAttempt.identifier == identifier))
            login_user(user, remember=form.remember.data)
            db.session.commit()

            target = request.args.get("next", "")
            return redirect(target if _is_safe_next(target) else url_for("admin.dashboard"))

        db.session.add(LoginAttempt(identifier=identifier))
        db.session.commit()
        # Same message either way: never reveal which accounts exist.
        flash("That email and password do not match an active account.", "error")

    return render_template("auth/login.html", form=form)


@auth_bp.route("/logout", methods=["POST"])
@login_required
def logout():
    logout_user()
    flash("Signed out.", "success")
    return redirect(url_for("auth.login"))
