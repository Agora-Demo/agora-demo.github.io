"""Import a Jekyll `_posts` directory into the database.

Run through the Flask CLI so it picks up the configured DATABASE_URL:

    flask import-jekyll --path _posts            # import
    flask import-jekyll --path _posts --dry-run  # report only

Bodies stay Markdown and go through the same render pipeline the editor uses.
The old permalink is stored on each article so `/YYYY/MM/DD/slug/` keeps
redirecting after the switch. Front-matter thumbnails are pulled in as media.

Named authors become **inactive** accounts: they own their articles in the
byline, but cannot sign in until an admin sets a password and activates them.
No member profiles are created — listing is opt-in and only the member
themselves may switch it on.
"""

from __future__ import annotations

import re
from datetime import datetime, time, timezone
from pathlib import Path

import frontmatter
from sqlalchemy import select

from app.cli import ensure_category
from app.extensions import db
from app.markdown import render_markdown
from app.media import UploadError, process_upload
from app.models import Article, ArticleRevision, Media, ROLE_AUTHOR, STATUS_PUBLISHED, User
from app.utils import excerpt_from_markdown, slugify, utcnow

FILENAME = re.compile(r"^(\d{4})-(\d{2})-(\d{2})-(.+)$")
IMPORTED_EMAIL_DOMAIN = "imported.invalid"  # RFC 2606 reserved: never deliverable


def _author_for(name: str) -> User | None:
    name = (name or "").strip()
    if not name:
        return None

    email = f"{slugify(name)}@{IMPORTED_EMAIL_DOMAIN}"
    user = db.session.scalar(select(User).where(User.email == email))
    if user is None:
        # No password set: `check_password` returns False for every attempt.
        user = User(email=email, name=name, role=ROLE_AUTHOR, active=False)
        db.session.add(user)
        db.session.flush()
    return user


def _media_for(relative_path: str, alt_text: str) -> Media | None:
    """Pull a front-matter image (assets/img/...) into the media library.

    Front matter points at the old Jekyll tree. That directory is gone after the
    rewrite, so fall back to the same filename under the app's static images.
    """
    if not relative_path:
        return None

    name = Path(relative_path).name
    candidates = [
        Path(relative_path.lstrip("/")),
        Path("app/static/img") / name,
        Path("assets/img") / name,
    ]
    path = next((candidate for candidate in candidates if candidate.is_file()), None)
    if path is None:
        return None
    try:
        media, _ = process_upload(path.read_bytes(), path.name, alt_text=alt_text)
        db.session.flush()
        return media
    except UploadError:
        return None


def import_file(path: Path, fallback_author: User | None = None) -> Article | None:
    """Import one post. Returns None when it is already present."""
    match = FILENAME.match(path.stem)
    if match is None:
        return None
    year, month, day, slug_part = match.groups()

    slug = slugify(slug_part)
    legacy_url = f"/{year}/{month}/{day}/{slug_part}/"

    if db.session.scalar(select(Article).where(Article.slug == slug)):
        return None

    post = frontmatter.load(path)
    meta = post.metadata
    body = post.content.strip()

    raw_date = meta.get("date")
    if isinstance(raw_date, datetime):
        published_at = raw_date if raw_date.tzinfo else raw_date.replace(tzinfo=timezone.utc)
    else:
        published_at = datetime.combine(
            datetime(int(year), int(month), int(day)).date(), time(9, 0), tzinfo=timezone.utc
        )

    author = _author_for(str(meta.get("author") or "")) or fallback_author
    thumbnail = _media_for(str(meta.get("thumbnail") or ""), str(meta.get("title") or ""))

    article = Article(
        slug=slug,
        title=str(meta.get("title") or slug_part.replace("-", " ").title()),
        excerpt=str(meta.get("excerpt") or "").strip() or excerpt_from_markdown(body),
        body_markdown=body,
        body_html=render_markdown(body),
        status=STATUS_PUBLISHED,
        featured=bool(meta.get("featured", False)),
        category=ensure_category(str(meta.get("category") or "")),
        author_id=author.id if author else None,
        updated_by_id=author.id if author else None,
        thumbnail_id=thumbnail.id if thumbnail else None,
        legacy_url=legacy_url,
        published_at=published_at,
        created_at=published_at,
        updated_at=published_at,
        current_version=1,
    )
    db.session.add(article)
    db.session.flush()

    db.session.add(
        ArticleRevision(
            article_id=article.id,
            version=1,
            title=article.title,
            excerpt=article.excerpt,
            body_markdown=article.body_markdown,
            note=f"Imported from {path.name}",
            edited_by_id=author.id if author else None,
            created_at=utcnow(),
        )
    )
    return article


def import_directory(directory: str, author_email: str | None = None, dry_run: bool = False) -> tuple[int, int]:
    """Import every post in `directory`. Returns (created, skipped)."""
    fallback = None
    if author_email:
        fallback = db.session.scalar(select(User).where(User.email == author_email.strip().lower()))
        if fallback is None:
            raise SystemExit(f"No account found for {author_email}.")

    created = skipped = 0
    for path in sorted(Path(directory).glob("*.md")):
        article = import_file(path, fallback_author=fallback)
        if article is None:
            skipped += 1
            print(f"  skip  {path.name} (already imported)")
        else:
            created += 1
            print(f"  add   {path.name} → /dispatches/{article.slug}/")

    if dry_run:
        print(f"\nDry run — nothing written. {created} new, {skipped} existing.")
    return created, skipped
