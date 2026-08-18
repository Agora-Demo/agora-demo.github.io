"""The public site, in the Assembly design."""

from __future__ import annotations

from email.utils import format_datetime

from flask import (
    Response,
    abort,
    current_app,
    flash,
    redirect,
    render_template,
    request,
    url_for,
)
from flask_login import current_user
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError

from ...extensions import db
from ...models import (
    Article,
    Category,
    Media,
    MemberProfile,
    Principle,
    STATUS_PUBLISHED,
    Subscriber,
    User,
    get_setting,
)
from ...utils import utcnow
from . import public_bp

HOME_DISPATCH_COUNT = 6


def site_navigation() -> list[dict[str, str]]:
    return [
        {"label": "Beliefs", "url": url_for("public.home") + "#believe"},
        {"label": "Work", "url": url_for("public.home") + "#work"},
        {"label": "Dispatches", "url": url_for("public.dispatches")},
        {"label": "Members", "url": url_for("public.members")},
        {"label": "Join", "url": url_for("public.home") + "#join"},
    ]


@public_bp.route("/healthz")
def healthz() -> Response:
    """Atlasflow's probe. Deliberately does no database work: it must answer
    well inside the 5 second timeout even when the database is slow."""
    return Response("ok", mimetype="text/plain")


@public_bp.route("/")
def home():
    dispatches = db.session.scalars(
        Article.published_query()
        .order_by(Article.published_at.desc())
        .limit(HOME_DISPATCH_COUNT)
    ).all()
    return render_template(
        "public/home.html",
        dispatches=dispatches,
        principles=Principle.ordered(),
        beliefs_heading=get_setting("beliefs_heading"),
    )


@public_bp.route("/dispatches/")
def dispatches():
    page = request.args.get("page", 1, type=int)
    pagination = db.paginate(
        Article.published_query().order_by(Article.published_at.desc()),
        page=page,
        per_page=current_app.config["ARTICLES_PER_PAGE"],
        error_out=False,
    )
    categories = db.session.scalars(select(Category).order_by(Category.name)).all()
    return render_template(
        "public/dispatches.html",
        pagination=pagination,
        articles=pagination.items,
        categories=categories,
        active_category=None,
    )


@public_bp.route("/category/<slug>/")
def category(slug: str):
    category_row = db.session.scalar(select(Category).where(Category.slug == slug))
    if category_row is None:
        abort(404)
    page = request.args.get("page", 1, type=int)
    pagination = db.paginate(
        Article.published_query()
        .where(Article.category_id == category_row.id)
        .order_by(Article.published_at.desc()),
        page=page,
        per_page=current_app.config["ARTICLES_PER_PAGE"],
        error_out=False,
    )
    categories = db.session.scalars(select(Category).order_by(Category.name)).all()
    return render_template(
        "public/dispatches.html",
        pagination=pagination,
        articles=pagination.items,
        categories=categories,
        active_category=category_row,
    )


@public_bp.route("/dispatches/<slug>/")
def article(slug: str):
    row = db.session.scalar(select(Article).where(Article.slug == slug))
    if row is None or row.deleted_at is not None:
        abort(404)
    if not row.is_published:
        # Unpublished work is visible to signed-in staff as a preview, nobody else.
        if not current_user.is_authenticated:
            abort(404)
        flash(f"Preview — this article is {row.status_label.lower()} and not public yet.", "notice")

    more = db.session.scalars(
        Article.published_query()
        .where(Article.id != row.id)
        .order_by(Article.published_at.desc())
        .limit(3)
    ).all()
    return render_template("public/article.html", article=row, more=more)


@public_bp.route("/members/")
def members():
    """Opt-in directory: only profiles the member switched on, on active accounts."""
    listed = (
        select(MemberProfile)
        .join(User, User.id == MemberProfile.user_id)
        .where(MemberProfile.listed.is_(True), User.active.is_(True))
    )

    role_filter = (request.args.get("role") or "").strip()
    if role_filter:
        listed = listed.where(MemberProfile.public_role == role_filter)

    page = request.args.get("page", 1, type=int)
    pagination = db.paginate(
        listed.order_by(MemberProfile.display_name, MemberProfile.user_id),
        page=page,
        per_page=current_app.config["MEMBERS_PER_PAGE"],
        error_out=False,
    )

    # Role chips, counted across every listed profile (not just this page).
    role_rows = db.session.execute(
        select(MemberProfile.public_role, func.count())
        .join(User, User.id == MemberProfile.user_id)
        .where(
            MemberProfile.listed.is_(True),
            User.active.is_(True),
            MemberProfile.public_role != "",
        )
        .group_by(MemberProfile.public_role)
        .order_by(func.count().desc(), MemberProfile.public_role)
    ).all()
    total_listed = db.session.scalar(
        select(func.count())
        .select_from(MemberProfile)
        .join(User, User.id == MemberProfile.user_id)
        .where(MemberProfile.listed.is_(True), User.active.is_(True))
    ) or 0

    return render_template(
        "public/members.html",
        pagination=pagination,
        profiles=pagination.items,
        roles=role_rows,
        active_role=role_filter,
        total_listed=total_listed,
    )


@public_bp.route("/media/<int:media_id>/<filename>")
def media(media_id: int, filename: str):
    row = db.session.get(Media, media_id)
    if row is None or row.filename != filename:
        abort(404)

    variant = row.best_variant(request.args.get("v", "content"))
    response = Response(variant.data, mimetype=variant.mime_type)
    response.headers["Content-Length"] = str(len(variant.data))
    # Content is immutable per (id, variant): the id changes when the bytes do.
    response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
    response.headers["Content-Disposition"] = f'inline; filename="{row.filename}"'
    response.headers["X-Content-Type-Options"] = "nosniff"
    # Uploaded files get their own, stricter policy than the rest of the site.
    response.headers["Content-Security-Policy"] = "default-src 'none'; style-src 'unsafe-inline'; sandbox"
    response.set_etag(f"{row.sha256}-{variant.name}")
    response.last_modified = row.created_at
    return response.make_conditional(request)


@public_bp.route("/subscribe", methods=["POST"])
def subscribe():
    """Join form. v1 stores the address; sending is a later phase."""
    email = (request.form.get("email") or "").strip().lower()
    if not email or "@" not in email or len(email) > 255:
        flash("That does not look like an email address.", "error")
        return redirect(url_for("public.home") + "#join")

    existing = db.session.scalar(select(Subscriber).where(Subscriber.email == email))
    if existing is None:
        db.session.add(Subscriber(email=email))
        try:
            db.session.commit()
        except SQLAlchemyError:
            db.session.rollback()
    flash("You're on the list. Welcome to the assembly.", "success")
    return redirect(url_for("public.home") + "#join")


@public_bp.route("/feed.xml")
def feed():
    articles = db.session.scalars(
        Article.published_query().order_by(Article.published_at.desc()).limit(20)
    ).all()
    built = articles[0].published_at if articles else utcnow()
    xml = render_template(
        "public/feed.xml",
        articles=articles,
        build_date=format_datetime(built),
        rfc822=format_datetime,
    )
    return Response(xml, mimetype="application/rss+xml")


@public_bp.route("/sitemap.xml")
def sitemap():
    articles = db.session.scalars(
        Article.published_query().order_by(Article.published_at.desc())
    ).all()
    categories = db.session.scalars(select(Category).order_by(Category.name)).all()
    xml = render_template("public/sitemap.xml", articles=articles, categories=categories)
    return Response(xml, mimetype="application/xml")


@public_bp.route("/robots.txt")
def robots():
    site_url = current_app.config["SITE_URL"]
    body = "\n".join(
        [
            "User-agent: *",
            "Allow: /",
            "Disallow: /admin/",
            "Disallow: /media/",
            "",
            f"Sitemap: {site_url}/sitemap.xml",
            "",
        ]
    )
    return Response(body, mimetype="text/plain")


@public_bp.route("/<int:year>/<int:month>/<int:day>/<slug>/")
def legacy_permalink(year: int, month: int, day: int, slug: str):
    """301 from the old Jekyll permalinks so existing links and search results survive."""
    path = f"/{year:04d}/{month:02d}/{day:02d}/{slug}/"
    row = db.session.scalar(select(Article).where(Article.legacy_url == path))
    if row is None:
        row = db.session.scalar(
            select(Article).where(Article.slug == slug, Article.status == STATUS_PUBLISHED)
        )
    if row is None or not row.is_published:
        abort(404)
    return redirect(row.url, code=301)
