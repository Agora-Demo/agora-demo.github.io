"""Flask CLI commands."""

from __future__ import annotations

import os
import secrets

import click
from flask import Flask
from sqlalchemy import select
from sqlalchemy.orm.attributes import flag_modified

from .extensions import db
from .models import ROLE_ADMIN, Category, User


def register(app: Flask) -> None:
    app.cli.add_command(seed_admin)
    app.cli.add_command(import_jekyll)
    app.cli.add_command(create_user)
    app.cli.add_command(rerender)


@click.command("seed-admin")
@click.option("--email", default=None, help="Defaults to SEED_ADMIN_EMAIL.")
@click.option("--password", default=None, help="Defaults to SEED_ADMIN_PASSWORD.")
@click.option("--name", default="Administrator")
def seed_admin(email: str | None, password: str | None, name: str) -> None:
    """Create the first admin account from the environment. Idempotent."""
    email = (email or os.environ.get("SEED_ADMIN_EMAIL", "")).strip().lower()
    password = password or os.environ.get("SEED_ADMIN_PASSWORD", "")
    if not email:
        raise click.ClickException("Set SEED_ADMIN_EMAIL or pass --email.")

    user = db.session.scalar(select(User).where(User.email == email))
    if user is not None:
        click.echo(f"{email} already exists (role: {user.role}). Nothing to do.")
        return

    if not password:
        password = secrets.token_urlsafe(16)
        click.echo(f"No password given, generated one: {password}")

    user = User(email=email, name=name, role=ROLE_ADMIN, active=True)
    user.set_password(password)
    db.session.add(user)
    db.session.commit()
    click.echo(f"Created admin {email}.")


@click.command("create-user")
@click.argument("email")
@click.argument("name")
@click.option("--role", default="author", type=click.Choice(["admin", "editor", "author"]))
@click.option("--password", default=None)
def create_user(email: str, name: str, role: str, password: str | None) -> None:
    """Create a team account."""
    email = email.strip().lower()
    if db.session.scalar(select(User).where(User.email == email)):
        raise click.ClickException(f"{email} already exists.")
    password = password or secrets.token_urlsafe(16)
    user = User(email=email, name=name, role=role, active=True)
    user.set_password(password)
    db.session.add(user)
    db.session.commit()
    click.echo(f"Created {role} {email} with password: {password}")


@click.command("rerender")
@click.option("--dry-run", is_flag=True, help="Report what would change and stop.")
def rerender(dry_run: bool) -> None:
    """Re-render every article's HTML from its Markdown.

    `body_html` is derived, so a fix to the render pipeline only reaches text
    that was already saved once it is re-rendered. Nothing else about the
    article changes — no new version, no revision, no edit timestamp.
    """
    from .markdown import render_markdown
    from .models import Article

    changed = 0
    articles = db.session.scalars(select(Article)).all()
    for article in articles:
        fresh = render_markdown(article.body_markdown)
        if fresh != article.body_html:
            changed += 1
            click.echo(f"  {'would update' if dry_run else 'updated'}  {article.slug}")
            if not dry_run:
                # Setting updated_at explicitly suppresses the onupdate default.
                # Nothing about the article really changed, and this timestamp is
                # the sitemap's lastmod — re-rendering must not tell crawlers
                # that every article was edited today.
                touched = article.updated_at
                article.body_html = fresh
                article.updated_at = touched
                # Re-assigning the same value leaves the attribute clean, which
                # would drop it from the UPDATE and let onupdate win anyway.
                flag_modified(article, "updated_at")

    if dry_run:
        db.session.rollback()
        click.echo(f"Dry run: {changed} of {len(articles)} articles would change.")
        return
    db.session.commit()
    click.echo(f"Re-rendered {changed} of {len(articles)} articles.")


@click.command("import-jekyll")
@click.option("--path", default="_posts", help="Directory of Jekyll posts.")
@click.option("--author-email", default=None, help="Fallback author for posts without one.")
@click.option("--dry-run", is_flag=True, help="Report what would be imported and stop.")
def import_jekyll(path: str, author_email: str | None, dry_run: bool) -> None:
    """Import Markdown posts from a Jekyll _posts directory."""
    from scripts.import_jekyll_posts import import_directory

    created, skipped = import_directory(path, author_email=author_email, dry_run=dry_run)
    if dry_run:
        db.session.rollback()
        click.echo(f"Dry run: {created} would be imported, {skipped} already present.")
        return
    db.session.commit()
    click.echo(f"Imported {created} articles, skipped {skipped} already present.")


def ensure_category(name: str) -> Category | None:
    """Get-or-create used by the importer and the admin forms."""
    from .utils import slugify

    name = (name or "").strip()
    if not name:
        return None
    slug = slugify(name)
    category = db.session.scalar(select(Category).where(Category.slug == slug))
    if category is None:
        category = Category(name=name, slug=slug)
        db.session.add(category)
        # No flush: callers assign this through a relationship, so SQLAlchemy
        # resolves the foreign key at commit. Flushing here would push a
        # half-built article row out early.
    return category
