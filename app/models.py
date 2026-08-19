"""Database models.

Types are chosen to run on both Postgres (production) and SQLite (tests):
JSON columns use the JSONB variant only on Postgres, and binary payloads use
portable LargeBinary. See plans/assembly-flask-rewrite.md §3.
"""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from argon2 import PasswordHasher
from argon2.exceptions import Argon2Error, VerifyMismatchError
from flask_login import UserMixin
from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Integer,
    JSON,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    func,
    select,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .extensions import db, login_manager
from .utils import monogram, utcnow

_hasher = PasswordHasher()

# JSONB where we have it, plain JSON on SQLite.
JSONType = JSON().with_variant(JSONB(), "postgresql")

ROLE_ADMIN = "admin"
ROLE_EDITOR = "editor"
ROLE_AUTHOR = "author"
ROLES = (ROLE_ADMIN, ROLE_EDITOR, ROLE_AUTHOR)
ROLE_LABELS = {
    ROLE_ADMIN: "Admin",
    ROLE_EDITOR: "Editor",
    ROLE_AUTHOR: "Author",
}

STATUS_DRAFT = "draft"
STATUS_IN_REVIEW = "in_review"
STATUS_PUBLISHED = "published"
STATUSES = (STATUS_DRAFT, STATUS_IN_REVIEW, STATUS_PUBLISHED)
STATUS_LABELS = {
    STATUS_DRAFT: "Draft",
    STATUS_IN_REVIEW: "In review",
    STATUS_PUBLISHED: "Published",
}

# Variant name -> target width in CSS pixels. `original` is stored untouched.
VARIANT_WIDTHS = {"thumb": 400, "content": 800, "hero": 1600}


class User(UserMixin, db.Model):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    email: Mapped[str] = mapped_column(String(255), unique=True, nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    password_hash: Mapped[Optional[str]] = mapped_column(String(255))
    role: Mapped[str] = mapped_column(String(20), nullable=False, default=ROLE_AUTHOR)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    profile: Mapped[Optional["MemberProfile"]] = relationship(
        back_populates="user", uselist=False, cascade="all, delete-orphan"
    )

    def set_password(self, password: str) -> None:
        self.password_hash = _hasher.hash(password)

    def check_password(self, password: str) -> bool:
        if not self.password_hash:
            return False
        try:
            _hasher.verify(self.password_hash, password)
        except (VerifyMismatchError, Argon2Error):
            return False
        if _hasher.check_needs_rehash(self.password_hash):
            self.password_hash = _hasher.hash(password)
        return True

    # Flask-Login: a deactivated account cannot hold a session.
    @property
    def is_active(self) -> bool:  # type: ignore[override]
        return bool(self.active)

    @property
    def is_admin(self) -> bool:
        return self.role == ROLE_ADMIN

    @property
    def can_publish(self) -> bool:
        """Editors and admins publish anything; authors submit for review."""
        return self.role in (ROLE_ADMIN, ROLE_EDITOR)

    def can_edit(self, article: "Article") -> bool:
        if self.can_publish:
            return True
        # Authors may edit their own work while it has not been published.
        return article.author_id == self.id and article.status != STATUS_PUBLISHED

    @property
    def role_label(self) -> str:
        return ROLE_LABELS.get(self.role, self.role)

    def __repr__(self) -> str:
        return f"<User {self.email}>"


@login_manager.user_loader
def load_user(user_id: str):
    return db.session.get(User, int(user_id))


class Media(db.Model):
    """An uploaded image. Bytes live in `variants`, behind the storage interface."""

    __tablename__ = "media"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    mime_type: Mapped[str] = mapped_column(String(80), nullable=False)
    byte_size: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    width: Mapped[Optional[int]] = mapped_column(Integer)
    height: Mapped[Optional[int]] = mapped_column(Integer)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    alt_text: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    uploaded_by_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)

    uploaded_by: Mapped[Optional[User]] = relationship()
    variants: Mapped[list["MediaVariant"]] = relationship(
        back_populates="media", cascade="all, delete-orphan", lazy="selectin"
    )

    @property
    def is_vector(self) -> bool:
        return self.mime_type == "image/svg+xml"

    def variant(self, name: str) -> Optional["MediaVariant"]:
        for variant in self.variants:
            if variant.name == name:
                return variant
        return None

    def best_variant(self, name: str) -> "MediaVariant":
        """Requested variant, falling back to the original."""
        return self.variant(name) or self.variant("original") or self.variants[0]

    @property
    def available_widths(self) -> list[tuple[str, int]]:
        out = []
        for variant in sorted(self.variants, key=lambda v: v.width or 0):
            if variant.name != "original" and variant.width:
                out.append((variant.name, variant.width))
        return out

    def url(self, variant: str = "content") -> str:
        from flask import url_for

        return url_for("public.media", media_id=self.id, filename=self.filename, v=variant)

    def markdown_snippet(self) -> str:
        return f"![{self.alt_text or self.filename}]({self.url('content')})"

    def __repr__(self) -> str:
        return f"<Media {self.id} {self.filename}>"


class MediaVariant(db.Model):
    __tablename__ = "media_variants"
    __table_args__ = (UniqueConstraint("media_id", "name", name="uq_media_variant"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    media_id: Mapped[int] = mapped_column(ForeignKey("media.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(20), nullable=False)
    mime_type: Mapped[str] = mapped_column(String(80), nullable=False)
    width: Mapped[Optional[int]] = mapped_column(Integer)
    height: Mapped[Optional[int]] = mapped_column(Integer)
    byte_size: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    data: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)

    media: Mapped[Media] = relationship(back_populates="variants")


class Category(db.Model):
    __tablename__ = "categories"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(80), nullable=False, unique=True)
    slug: Mapped[str] = mapped_column(String(80), nullable=False, unique=True, index=True)

    articles: Mapped[list["Article"]] = relationship(back_populates="category")

    @property
    def url(self) -> str:
        from flask import url_for

        return url_for("public.category", slug=self.slug)

    def __repr__(self) -> str:
        return f"<Category {self.slug}>"


class Article(db.Model):
    __tablename__ = "articles"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    slug: Mapped[str] = mapped_column(String(200), nullable=False, unique=True, index=True)
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    excerpt: Mapped[str] = mapped_column(Text, nullable=False, default="")
    body_markdown: Mapped[str] = mapped_column(Text, nullable=False, default="")
    body_html: Mapped[str] = mapped_column(Text, nullable=False, default="")
    status: Mapped[str] = mapped_column(String(20), nullable=False, default=STATUS_DRAFT, index=True)
    featured: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    category_id: Mapped[Optional[int]] = mapped_column(ForeignKey("categories.id", ondelete="SET NULL"))
    author_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    updated_by_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    thumbnail_id: Mapped[Optional[int]] = mapped_column(ForeignKey("media.id", ondelete="SET NULL"))

    # Jekyll permalink this article was imported from, for 301 redirects.
    legacy_url: Mapped[Optional[str]] = mapped_column(String(300), index=True)

    published_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)
    deleted_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), index=True)

    # Optimistic locking: bumped on every save, checked against the form's copy.
    current_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)

    category: Mapped[Optional[Category]] = relationship(back_populates="articles")
    author: Mapped[Optional[User]] = relationship(foreign_keys=[author_id])
    updated_by: Mapped[Optional[User]] = relationship(foreign_keys=[updated_by_id])
    thumbnail: Mapped[Optional[Media]] = relationship()
    revisions: Mapped[list["ArticleRevision"]] = relationship(
        back_populates="article",
        cascade="all, delete-orphan",
        order_by="ArticleRevision.version.desc()",
    )

    @property
    def is_published(self) -> bool:
        return self.status == STATUS_PUBLISHED and self.deleted_at is None

    @property
    def is_deleted(self) -> bool:
        return self.deleted_at is not None

    @property
    def status_label(self) -> str:
        return STATUS_LABELS.get(self.status, self.status)

    @property
    def url(self) -> str:
        from flask import url_for

        return url_for("public.article", slug=self.slug)

    def absolute_url(self) -> str:
        from flask import current_app

        return current_app.config["SITE_URL"] + self.url

    @property
    def display_date(self) -> Optional[datetime]:
        return self.published_at or self.created_at

    @staticmethod
    def published_query():
        """Base query for everything the public site may show."""
        return select(Article).where(
            Article.status == STATUS_PUBLISHED,
            Article.deleted_at.is_(None),
            Article.published_at.is_not(None),
        )

    def __repr__(self) -> str:
        return f"<Article {self.slug} [{self.status}]>"


class ArticleRevision(db.Model):
    """One saved state of an article. Every save appends one; any can be restored."""

    __tablename__ = "article_revisions"
    __table_args__ = (UniqueConstraint("article_id", "version", name="uq_revision_version"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    article_id: Mapped[int] = mapped_column(ForeignKey("articles.id", ondelete="CASCADE"), index=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    excerpt: Mapped[str] = mapped_column(Text, nullable=False, default="")
    body_markdown: Mapped[str] = mapped_column(Text, nullable=False, default="")
    note: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    edited_by_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)

    article: Mapped[Article] = relationship(back_populates="revisions")
    edited_by: Mapped[Optional[User]] = relationship()

    def __repr__(self) -> str:
        return f"<Revision {self.article_id} v{self.version}>"


class MemberProfile(db.Model):
    """Opt-in public listing. Off by default; only the member can switch it on."""

    __tablename__ = "member_profiles"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    display_name: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    public_role: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    bio_markdown: Mapped[str] = mapped_column(Text, nullable=False, default="")
    bio_html: Mapped[str] = mapped_column(Text, nullable=False, default="")
    photo_id: Mapped[Optional[int]] = mapped_column(ForeignKey("media.id", ondelete="SET NULL"))
    links: Mapped[list] = mapped_column(JSONType, nullable=False, default=list)
    listed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

    user: Mapped[User] = relationship(back_populates="profile")
    photo: Mapped[Optional[Media]] = relationship()

    MAX_LINKS = 5

    @property
    def name(self) -> str:
        """Whatever the member chose to be called here — never the account name by default."""
        return self.display_name or self.user.name

    @property
    def monogram(self) -> str:
        return monogram(self.name)

    @property
    def is_public(self) -> bool:
        return bool(self.listed and self.user and self.user.active)

    def __repr__(self) -> str:
        return f"<MemberProfile {self.user_id} listed={self.listed}>"


class Principle(db.Model):
    """One entry in the home page's "What we hold to be true" section.

    The numbering shown on the page (01, 02, …) comes from `position`, so
    reordering renumbers the section automatically.
    """

    __tablename__ = "principles"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    position: Mapped[int] = mapped_column(Integer, nullable=False, default=0, index=True)
    heading: Mapped[str] = mapped_column(String(300), nullable=False, default="")
    body: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)
    updated_by_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))

    updated_by: Mapped[Optional[User]] = relationship()

    @staticmethod
    def ordered() -> list["Principle"]:
        return list(db.session.scalars(select(Principle).order_by(Principle.position, Principle.id)).all())

    def __repr__(self) -> str:
        return f"<Principle {self.position} {self.heading[:30]!r}>"


class SiteSetting(db.Model):
    """Small pieces of editable page copy that are not worth their own table."""

    __tablename__ = "site_settings"

    key: Mapped[str] = mapped_column(String(80), primary_key=True)
    value: Mapped[str] = mapped_column(Text, nullable=False, default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


# Defaults live here so a missing row renders the design's original copy
# rather than an empty page.
SETTING_DEFAULTS = {
    "beliefs_heading": "What we hold to be true",
}


def get_setting(key: str) -> str:
    row = db.session.get(SiteSetting, key)
    if row is not None and row.value.strip():
        return row.value
    return SETTING_DEFAULTS.get(key, "")


def set_setting(key: str, value: str) -> None:
    row = db.session.get(SiteSetting, key)
    if row is None:
        row = SiteSetting(key=key)
        db.session.add(row)
    row.value = value


IMPORT_PENDING = "pending"
IMPORT_RUNNING = "running"
IMPORT_DONE = "done"
IMPORT_FAILED = "failed"


class PdfImport(db.Model):
    """One PDF being turned into Markdown, a page at a time.

    The job lives in the database rather than in memory: the app runs several
    replicas, and the browser polling for progress may reach a different one
    than the worker that is doing the reading.
    """

    __tablename__ = "pdf_imports"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    filename: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    status: Mapped[str] = mapped_column(String(20), nullable=False, default=IMPORT_PENDING, index=True)
    total_pages: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    completed_pages: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # Pages the model could not finish; the draft marks each one in place.
    incomplete_pages: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    markdown: Mapped[str] = mapped_column(Text, nullable=False, default="")
    error: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    created_by_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

    created_by: Mapped[Optional[User]] = relationship()

    @property
    def finished(self) -> bool:
        return self.status in (IMPORT_DONE, IMPORT_FAILED)

    @property
    def progress(self) -> int:
        if not self.total_pages:
            return 0
        return round(self.completed_pages / self.total_pages * 100)

    def __repr__(self) -> str:
        return f"<PdfImport {self.id} {self.status} {self.completed_pages}/{self.total_pages}>"


class Subscriber(db.Model):
    """Newsletter signups from the join form. Stored only; no sending in v1."""

    __tablename__ = "subscribers"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    email: Mapped[str] = mapped_column(String(255), unique=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class LoginAttempt(db.Model):
    """Failed sign-ins, for the login rate limit. Stateless app, so it lives in the DB."""

    __tablename__ = "login_attempts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    identifier: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


def count_recent_failures(identifier: str, since: datetime) -> int:
    return db.session.scalar(
        select(func.count())
        .select_from(LoginAttempt)
        .where(LoginAttempt.identifier == identifier, LoginAttempt.created_at >= since)
    ) or 0
