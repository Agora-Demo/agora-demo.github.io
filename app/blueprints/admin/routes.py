"""The backend: articles, revisions, media, member profiles, users."""

from __future__ import annotations

import secrets
from datetime import timedelta
from difflib import unified_diff
from functools import wraps
from threading import Thread
from urllib.parse import urlencode

from flask import (
    abort,
    current_app,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    url_for,
)
from flask_login import current_user, login_required
from sqlalchemy import func, or_, select
from werkzeug.exceptions import RequestEntityTooLarge

from ...cli import ensure_category
from ...extensions import db
from ...markdown import render_bio, render_markdown
from ...media import UploadError, delete_media, humanize_bytes, process_upload, references_to, search_media
from ...merge import has_conflict_markers, merge_edit, normalize_newlines
from ...pdf_import import (
    PdfImportError,
    combine,
    count_pages,
    extract_pages,
    looks_like_pdf,
    transcribe_page,
)
from ...models import (
    Article,
    ArticleRevision,
    Category,
    Media,
    IMPORT_DONE,
    IMPORT_FAILED,
    IMPORT_PENDING,
    IMPORT_RUNNING,
    MemberProfile,
    PdfImport,
    Principle,
    ROLE_ADMIN,
    ROLES,
    STATUS_DRAFT,
    STATUS_IN_REVIEW,
    STATUS_PUBLISHED,
    STATUSES,
    User,
    get_setting,
    set_setting,
)
from ...utils import excerpt_from_markdown, slugify, unique_slug, utcnow
from . import admin_bp
from .forms import ArticleForm, BeliefsHeadingForm, ConfirmForm, PrincipleForm, ProfileForm, UserForm


def admin_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not current_user.is_admin:
            abort(403)
        return view(*args, **kwargs)

    return wrapped


def publisher_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not current_user.can_publish:
            abort(403)
        return view(*args, **kwargs)

    return wrapped


@admin_bp.before_request
@login_required
def require_login():
    """Every backend route needs a session."""


# ---------------------------------------------------------------- dashboard


@admin_bp.route("/")
def dashboard():
    live = Article.deleted_at.is_(None)
    in_review = db.session.scalars(
        select(Article).where(live, Article.status == STATUS_IN_REVIEW).order_by(Article.updated_at.desc())
    ).all()
    drafts = db.session.scalars(
        select(Article).where(live, Article.status == STATUS_DRAFT).order_by(Article.updated_at.desc()).limit(10)
    ).all()
    recent = db.session.scalars(
        select(Article).where(live).order_by(Article.updated_at.desc()).limit(8)
    ).all()
    counts = {
        status: db.session.scalar(
            select(func.count()).select_from(Article).where(live, Article.status == status)
        ) or 0
        for status in STATUSES
    }
    counts["trash"] = db.session.scalar(
        select(func.count()).select_from(Article).where(Article.deleted_at.is_not(None))
    ) or 0
    return render_template(
        "admin/dashboard.html",
        in_review=in_review,
        drafts=drafts,
        recent=recent,
        counts=counts,
        confirm_form=ConfirmForm(),
    )


# ----------------------------------------------------------------- articles


@admin_bp.route("/articles")
def articles():
    status = (request.args.get("status") or "").strip()
    category_slug = (request.args.get("category") or "").strip()
    author_id = request.args.get("author", type=int)
    query = (request.args.get("q") or "").strip()
    show_trash = request.args.get("trash") == "1"

    stmt = select(Article)
    stmt = stmt.where(Article.deleted_at.is_not(None)) if show_trash else stmt.where(Article.deleted_at.is_(None))
    if status in STATUSES:
        stmt = stmt.where(Article.status == status)
    if category_slug:
        stmt = stmt.join(Category).where(Category.slug == category_slug)
    if author_id:
        stmt = stmt.where(Article.author_id == author_id)
    if query:
        like = f"%{query}%"
        stmt = stmt.where(or_(Article.title.ilike(like), Article.body_markdown.ilike(like)))

    page = request.args.get("page", 1, type=int)
    pagination = db.paginate(stmt.order_by(Article.updated_at.desc()), page=page, per_page=25, error_out=False)

    return render_template(
        "admin/articles.html",
        pagination=pagination,
        articles=pagination.items,
        categories=db.session.scalars(select(Category).order_by(Category.name)).all(),
        authors=db.session.scalars(select(User).order_by(User.name)).all(),
        filters={
            "status": status,
            "category": category_slug,
            "author": author_id,
            "q": query,
            "trash": show_trash,
        },
        confirm_form=ConfirmForm(),
    )


def _slug_taken(slug: str, exclude_id: int | None = None) -> bool:
    stmt = select(Article.id).where(Article.slug == slug)
    if exclude_id:
        stmt = stmt.where(Article.id != exclude_id)
    return db.session.scalar(stmt) is not None


def _record_revision(article: Article, note: str) -> None:
    db.session.add(
        ArticleRevision(
            article=article,
            version=article.current_version,
            title=article.title,
            excerpt=article.excerpt,
            body_markdown=article.body_markdown,
            note=note,
            edited_by_id=current_user.id,
        )
    )


def _apply_form(article: Article, form: ArticleForm, is_new: bool, merged_from: int | None = None) -> None:
    # A new article is already in the session but not yet valid (no slug), so
    # every lookup below runs with autoflush off — otherwise the first query
    # would try to write the half-built row.
    with db.session.no_autoflush:
        article.title = form.title.data.strip()
        article.body_markdown = normalize_newlines(form.body_markdown.data)
        article.body_html = render_markdown(article.body_markdown)
        article.excerpt = (form.excerpt.data or "").strip() or excerpt_from_markdown(article.body_markdown)
        article.featured = bool(form.featured.data)
        article.thumbnail_id = form.thumbnail_id.data or None
        article.category = ensure_category(form.category.data)

        desired_slug = (form.slug.data or "").strip() or article.title
        slug = slugify(desired_slug)
        if is_new or slug != article.slug:
            article.slug = unique_slug(slug, lambda candidate: _slug_taken(candidate, article.id))

    # Authors submit for review; only editors and admins publish.
    status = form.status.data if form.status.data in STATUSES else STATUS_DRAFT
    if status == STATUS_PUBLISHED and not current_user.can_publish:
        status = STATUS_IN_REVIEW
        flash("Saved for review — publishing is done by an editor.", "notice")
    article.status = status
    if status == STATUS_PUBLISHED and article.published_at is None:
        article.published_at = utcnow()

    article.updated_by_id = current_user.id
    article.current_version += 1

    note = (form.note.data or "").strip()
    if merged_from:
        merge_note = f"Merged with v{merged_from}"
        note = f"{note} · {merge_note}" if note else merge_note
    _record_revision(article, note[:200])


@admin_bp.route("/articles/new", methods=["GET", "POST"])
def article_new():
    form = ArticleForm()
    if request.method == "GET":
        form.status.data = STATUS_DRAFT

    if form.validate_on_submit():
        article = Article(author_id=current_user.id, current_version=0)
        db.session.add(article)
        _apply_form(article, form, is_new=True)
        db.session.commit()
        flash(f"“{article.title}” created.", "success")
        return redirect(url_for("admin.article_edit", article_id=article.id))

    return render_template(
        "admin/article_form.html",
        form=form,
        article=None,
        media_items=search_media(),
        categories=db.session.scalars(select(Category).order_by(Category.name)).all(),
        conflict=None,
    )


def _blocks_publishing(form: ArticleForm) -> bool:
    """Unresolved conflict markers must never reach the public site.

    Saving them as a draft is fine — that is work in progress — but publishing
    them is not, so only the publish is refused.
    """
    if not has_conflict_markers(form.body_markdown.data or ""):
        return False
    if form.status.data == STATUS_PUBLISHED:
        flash(
            "This draft still has unresolved conflict markers (<<<<<<<). "
            "Settle them before publishing — save as a draft in the meantime.",
            "error",
        )
        return True
    flash("Saved with unresolved conflict markers still in the text.", "notice")
    return False


def _merge_concurrent_edit(article: Article, form: ArticleForm, base_version: int) -> dict | None:
    """Someone saved while this form was open. Merge instead of refusing.

    Returns None when the merge was clean and saved, otherwise a description of
    what still needs a person. In the second case the form is handed back
    holding the *merged* text, so the next save keeps both sides' work rather
    than overwriting theirs.
    """
    editor_name = article.updated_by.name if article.updated_by else "Someone else"
    their_version = article.current_version

    base_revision = db.session.scalar(
        select(ArticleRevision).where(
            ArticleRevision.article_id == article.id,
            ArticleRevision.version == base_version,
        )
    )

    # Re-arm against what is current now, so the next save is accepted.
    form.base_version.data = str(their_version)

    if base_revision is None:
        # Without the starting point there is nothing to merge against.
        flash(
            f"{editor_name} saved this article while you were editing, and the version you "
            "started from is no longer on record, so it could not be merged. Compare the "
            "versions in the history, then save again to keep your text.",
            "error",
        )
        return {
            "editor": editor_name,
            "their_version": their_version,
            "when": article.updated_at,
            "unmergeable": True,
        }

    merged = merge_edit(
        base={
            "title": base_revision.title,
            "excerpt": base_revision.excerpt,
            "body": base_revision.body_markdown,
        },
        theirs={
            "title": article.title,
            "excerpt": article.excerpt,
            "body": article.body_markdown,
        },
        mine={
            "title": form.title.data or "",
            # A blank excerpt means "derive it from the body", not "clear it",
            # so it counts as no opinion rather than an edit to empty.
            "excerpt": (form.excerpt.data or "").strip() or base_revision.excerpt,
            "body": form.body_markdown.data or "",
        },
        mine_label="Your version",
        theirs_label=f"{editor_name}'s version (v{their_version})",
    )

    # Whatever happens next, the form carries the merged result from here on.
    form.title.data = merged.title
    form.excerpt.data = merged.excerpt
    form.body_markdown.data = merged.body

    if merged.clean:
        if _blocks_publishing(form):
            return {
                "editor": editor_name,
                "their_version": their_version,
                "when": article.updated_at,
                "merged": merged,
            }
        _apply_form(article, form, is_new=False, merged_from=their_version)
        db.session.commit()
        flash(
            f"Merged {editor_name}'s changes (v{their_version}) into yours and saved as "
            f"v{article.current_version}. Nothing of either version was lost.",
            "success",
        )
        return None

    flash(
        f"{editor_name} saved v{their_version} while you were editing. Everything that could be "
        "merged has been folded into the text below — what is left is marked, and needs you to "
        "pick the wording.",
        "error",
    )
    return {
        "editor": editor_name,
        "their_version": their_version,
        "when": article.updated_at,
        "merged": merged,
    }


@admin_bp.route("/articles/<int:article_id>/edit", methods=["GET", "POST"])
def article_edit(article_id: int):
    article = db.session.get(Article, article_id)
    if article is None:
        abort(404)
    if not current_user.can_edit(article):
        abort(403)

    form = ArticleForm(obj=article if request.method == "GET" else None)
    conflict = None

    if request.method == "GET":
        form.category.data = article.category.name if article.category else ""
        form.base_version.data = str(article.current_version)
        form.note.data = ""
    elif form.validate_on_submit():
        try:
            base_version = int(form.base_version.data or 0)
        except ValueError:
            base_version = 0

        if base_version == article.current_version:
            # Nobody else touched it: the ordinary save.
            if _blocks_publishing(form):
                pass  # message already flashed; fall through and re-render
            else:
                _apply_form(article, form, is_new=False)
                db.session.commit()
                flash(f"Saved “{article.title}”.", "success")
                return redirect(url_for("admin.article_edit", article_id=article.id))
        else:
            conflict = _merge_concurrent_edit(article, form, base_version)
            if conflict is None:
                return redirect(url_for("admin.article_edit", article_id=article.id))

    return render_template(
        "admin/article_form.html",
        form=form,
        article=article,
        media_items=search_media(),
        categories=db.session.scalars(select(Category).order_by(Category.name)).all(),
        conflict=conflict,
    )


@admin_bp.route("/articles/<int:article_id>/delete", methods=["POST"])
@publisher_required
def article_delete(article_id: int):
    article = db.session.get(Article, article_id)
    if article is None:
        abort(404)
    if not ConfirmForm().validate_on_submit():
        abort(400)
    article.deleted_at = utcnow()
    db.session.commit()
    flash(f"“{article.title}” moved to trash. It can be restored.", "notice")
    return redirect(url_for("admin.articles"))


@admin_bp.route("/articles/<int:article_id>/restore", methods=["POST"])
@publisher_required
def article_restore(article_id: int):
    article = db.session.get(Article, article_id)
    if article is None:
        abort(404)
    if not ConfirmForm().validate_on_submit():
        abort(400)
    article.deleted_at = None
    db.session.commit()
    flash(f"“{article.title}” restored.", "success")
    return redirect(url_for("admin.articles", trash="1"))


@admin_bp.route("/articles/<int:article_id>/purge", methods=["POST"])
@admin_required
def article_purge(article_id: int):
    article = db.session.get(Article, article_id)
    if article is None:
        abort(404)
    if not ConfirmForm().validate_on_submit():
        abort(400)
    if article.deleted_at is None:
        flash("Move an article to trash before deleting it permanently.", "error")
        return redirect(url_for("admin.articles"))
    title = article.title
    db.session.delete(article)
    db.session.commit()
    flash(f"“{title}” deleted permanently.", "notice")
    return redirect(url_for("admin.articles", trash="1"))


@admin_bp.route("/articles/<int:article_id>/revisions")
def article_revisions(article_id: int):
    article = db.session.get(Article, article_id)
    if article is None:
        abort(404)

    # revisions come newest-first; diff each against the one before it.
    revisions = article.revisions
    diffs: dict[int, dict] = {}
    for newer, older in zip(revisions, revisions[1:]):
        lines = list(
            unified_diff(
                older.body_markdown.splitlines(),
                newer.body_markdown.splitlines(),
                lineterm="",
                n=2,
            )
        )[2:]  # drop the ---/+++ file headers
        if lines:
            diffs[newer.version] = {
                "lines": lines[:400],
                "added": sum(1 for line in lines if line.startswith("+")),
                "removed": sum(1 for line in lines if line.startswith("-")),
            }

    return render_template(
        "admin/revisions.html",
        article=article,
        revisions=revisions,
        diffs=diffs,
        confirm_form=ConfirmForm(),
    )


@admin_bp.route("/articles/<int:article_id>/revisions/<int:version>/restore", methods=["POST"])
def revision_restore(article_id: int, version: int):
    article = db.session.get(Article, article_id)
    if article is None:
        abort(404)
    if not current_user.can_edit(article):
        abort(403)
    if not ConfirmForm().validate_on_submit():
        abort(400)

    revision = db.session.scalar(
        select(ArticleRevision).where(
            ArticleRevision.article_id == article.id, ArticleRevision.version == version
        )
    )
    if revision is None:
        abort(404)

    article.title = revision.title
    article.excerpt = revision.excerpt
    article.body_markdown = revision.body_markdown
    article.body_html = render_markdown(revision.body_markdown)
    article.updated_by_id = current_user.id
    article.current_version += 1
    _record_revision(article, f"Restored from v{version}")
    db.session.commit()

    flash(f"Restored version {version}.", "success")
    return redirect(url_for("admin.article_edit", article_id=article.id))


# ------------------------------------------------------------- writing guide

# Every example is rendered through the real pipeline further down, so this page
# can never drift from what the editor actually does.
MARKDOWN_GUIDE = [
    {
        "title": "Text",
        "note": "The headline is its own field, so start headings inside the body at level two.",
        "items": [
            ("A section heading", "## The vote, line by line"),
            ("A smaller heading", "### What changed in committee"),
            ("Emphasis", "The motion passed **unanimously**, which is *not* what anyone expected."),
            ("A quote to pull out", "> Secrecy protects the ballot, never the process."),
        ],
    },
    {
        "title": "Links and lists",
        "note": "Outbound links are marked nofollow automatically. Only http, https, and mailto survive.",
        "items": [
            ("A link", "Read the [full ruling](https://example.org/ruling) before the hearing."),
            ("A list", "- Automatic registration\n- Same-day registration\n- Restored rights"),
            ("A numbered list", "1. File the request\n2. Wait 20 days\n3. Publish what comes back"),
        ],
    },
    {
        "title": "Images",
        "note": "Drag a file onto the editor and this snippet is written for you. "
                "The text in the brackets becomes both the caption and the description "
                "screen readers read, so write it for a person.",
        "items": [],  # filled in below with a real image when one exists
    },
    {
        "title": "Charts",
        "note": "Supply the datapoints only — the house style does the rest, so every chart across "
                "the site matches. Types: line, bar, area, scatter, donut.",
        "items": [
            (
                "A line chart",
                "```chart\ntype: line\ntitle: Members by year\nx: [2023, 2024, 2025, 2026]\n"
                "series:\n  - name: Members\n    data: [143000, 198000, 241000, 268000]\n```",
            ),
            (
                "Two series, as bars",
                "```chart\ntype: bar\ntitle: Reforms won\nx: [2024, 2025, 2026]\n"
                "series:\n  - name: Passed\n    data: [14, 9, 11]\n"
                "  - name: Blocked\n    data: [3, 6, 2]\n```",
            ),
            (
                "Shares of a whole",
                "```chart\ntype: donut\ntitle: Where the money came from\nx: [Members, Grants, Events]\n"
                "series:\n  - name: Share\n    data: [72, 19, 9]\n```",
            ),
        ],
    },
    {
        "title": "Tables and rules",
        "note": "Wide tables scroll inside themselves, so they never push the page sideways.",
        "items": [
            (
                "A table",
                "| County | Registered | Turnout |\n| --- | --- | --- |\n"
                "| Dauphin | 41,880 | 62% |\n| Lehigh | 27,204 | 58% |",
            ),
            ("A divider", "Before the break.\n\n---\n\nAfter the break."),
            ("Code", "Use `sslmode=require` in the connection string."),
        ],
    },
]


@admin_bp.route("/help/markdown")
def markdown_help():
    """How to write for this site, demonstrated with the real renderer."""
    groups = [dict(group, items=list(group["items"])) for group in MARKDOWN_GUIDE]

    # Show the image example with a real upload when the library has one, so the
    # caption and responsive sources are the genuine article.
    newest = db.session.scalar(select(Media).order_by(Media.created_at.desc()))
    if newest is not None:
        example_url = newest.url("content")
        alt = newest.alt_text or "Members outside the statehouse"
    else:
        example_url = url_for("static", filename="img/post-landscape-1.jpg")
        alt = "Members outside the statehouse"
    for group in groups:
        if group["title"] == "Images":
            group["items"] = [("An image with a caption", f"![{alt}]({example_url})")]

    for group in groups:
        group["items"] = [
            {"label": label, "source": source, "html": render_markdown(source)}
            for label, source in group["items"]
        ]

    return render_template("admin/markdown_help.html", groups=groups)


# ------------------------------------------------------------------- editor


@admin_bp.route("/api/preview", methods=["POST"])
def api_preview():
    """Markdown in, sanitized HTML out — the same pipeline that publishing uses."""
    payload = request.get_json(silent=True) or {}
    html = render_markdown(payload.get("markdown", ""))
    return jsonify({"html": html})


@admin_bp.route("/api/media", methods=["POST"])
def api_media_upload():
    upload = request.files.get("file")
    if upload is None or not upload.filename:
        return jsonify({"error": "No file was received."}), 400

    try:
        data = upload.read()
        media, created = process_upload(
            data,
            upload.filename,
            uploaded_by_id=current_user.id,
            alt_text=(request.form.get("alt") or "").strip(),
        )
        db.session.commit()
    except UploadError as exc:
        db.session.rollback()
        return jsonify({"error": str(exc)}), 400
    except RequestEntityTooLarge:
        db.session.rollback()
        return jsonify({"error": f"That file is over the {current_app.config['MAX_UPLOAD_MB']} MB limit."}), 413

    return jsonify(
        {
            "id": media.id,
            "url": media.url("content"),
            "snippet": media.markdown_snippet(),
            "filename": media.filename,
            "alt": media.alt_text,
            "thumb": media.url("thumb"),
            "reused": not created,
        }
    )


# --------------------------------------------------------------- pdf import


def _litellm_settings() -> dict:
    return {
        "model": current_app.config["LITELLM_MODEL"],
        "api_base": current_app.config["LITELLM_API_BASE"],
        "api_key": current_app.config["LITELLM_API_KEY"],
        "max_tokens": current_app.config["LITELLM_MAX_TOKENS"],
        "max_tokens_ceiling": current_app.config["LITELLM_MAX_TOKENS_CEILING"],
        "timeout": current_app.config["LITELLM_TIMEOUT"],
        "vision": current_app.config["PDF_IMPORT_VISION"],
        "disable_thinking": current_app.config["LITELLM_DISABLE_THINKING"],
    }


def _run_pdf_import(app, job_id: int, data: bytes) -> None:
    """Read the PDF page by page in a worker thread, recording progress as it goes."""
    with app.app_context():
        job = db.session.get(PdfImport, job_id)
        if job is None:
            return
        try:
            pages = extract_pages(
                data,
                max_pages=app.config["PDF_IMPORT_MAX_PAGES"],
                with_images=app.config["PDF_IMPORT_VISION"],
            )
            job.total_pages = len(pages)
            job.status = IMPORT_RUNNING
            db.session.commit()

            settings = _litellm_settings()
            # Shared across pages so what we learn about this endpoint on the
            # first page is applied to the rest.
            state: dict = {}
            transcribed: list[str] = []
            incomplete = 0
            for page in pages:
                result = transcribe_page(page, len(pages), settings, state)
                transcribed.append(result.text)
                if result.truncated:
                    incomplete += 1
                # Commit per page so the browser sees progress and a crash keeps
                # whatever was already read.
                job.completed_pages = page.number
                job.incomplete_pages = incomplete
                job.markdown = combine(transcribed)
                job.updated_at = utcnow()
                db.session.commit()

            job.status = IMPORT_DONE
            db.session.commit()

        except PdfImportError as exc:
            db.session.rollback()
            _fail_job(job_id, str(exc))
        except Exception as exc:  # noqa: BLE001 - never leave a job hanging
            app.logger.exception("PDF import %s failed", job_id)
            db.session.rollback()
            _fail_job(job_id, f"Something went wrong reading the PDF: {exc}"[:400])


def _fail_job(job_id: int, message: str) -> None:
    job = db.session.get(PdfImport, job_id)
    if job is not None:
        job.status = IMPORT_FAILED
        job.error = message[:500]
        db.session.commit()


@admin_bp.route("/api/pdf-import", methods=["POST"])
def api_pdf_import():
    if not current_app.config["LITELLM_MODEL"]:
        return jsonify({"error": "PDF import is not configured. Set LITELLM_MODEL."}), 503

    upload = request.files.get("file")
    if upload is None or not upload.filename:
        return jsonify({"error": "No file was received."}), 400

    data = upload.read()
    limit_mb = current_app.config["PDF_IMPORT_MAX_MB"]
    if len(data) > limit_mb * 1024 * 1024:
        return jsonify({"error": f"That PDF is over the {limit_mb} MB limit."}), 413
    if not looks_like_pdf(data):
        return jsonify({"error": "That file is not a PDF."}), 400

    try:
        total = count_pages(data)
    except PdfImportError as exc:
        return jsonify({"error": str(exc)}), 400

    max_pages = current_app.config["PDF_IMPORT_MAX_PAGES"]
    job = PdfImport(
        filename=upload.filename[:255],
        status=IMPORT_PENDING,
        total_pages=min(total, max_pages),
        created_by_id=current_user.id,
    )
    db.session.add(job)
    db.session.commit()

    thread = Thread(
        target=_run_pdf_import,
        args=(current_app._get_current_object(), job.id, data),
        daemon=True,
        name=f"pdf-import-{job.id}",
    )
    thread.start()

    return jsonify(
        {
            "id": job.id,
            "total_pages": job.total_pages,
            "pages_in_file": total,
            "truncated": total > max_pages,
        }
    )


@admin_bp.route("/api/pdf-import/<int:job_id>")
def api_pdf_import_status(job_id: int):
    job = db.session.get(PdfImport, job_id)
    if job is None or job.created_by_id != current_user.id:
        # A job is only ever the business of the person who started it.
        abort(404)

    # A worker whose replica died would otherwise show progress forever.
    if not job.finished:
        stale_after = timedelta(minutes=current_app.config["PDF_IMPORT_STALE_MINUTES"])
        if utcnow() - job.updated_at > stale_after:
            job.status = IMPORT_FAILED
            job.error = "The import stopped responding. Try again."
            db.session.commit()

    payload = {
        "id": job.id,
        "status": job.status,
        "completed_pages": job.completed_pages,
        "total_pages": job.total_pages,
        "incomplete_pages": job.incomplete_pages,
        "progress": job.progress,
        "error": job.error,
    }
    if job.status == IMPORT_DONE:
        payload["markdown"] = job.markdown
    return jsonify(payload)


# -------------------------------------------------------------------- media


@admin_bp.route("/media")
def media_library():
    query = (request.args.get("q") or "").strip()
    items = search_media(query)
    return render_template(
        "admin/media.html",
        items=items,
        query=query,
        humanize_bytes=humanize_bytes,
        confirm_form=ConfirmForm(),
    )


@admin_bp.route("/media/<int:media_id>/delete", methods=["POST"])
def media_delete(media_id: int):
    media = db.session.get(Media, media_id)
    if media is None:
        abort(404)
    if not ConfirmForm().validate_on_submit():
        abort(400)

    used_by = references_to(media)
    if used_by:
        flash(
            f"“{media.filename}” is still used by {', '.join(used_by[:3])}"
            + (f" and {len(used_by) - 3} more" if len(used_by) > 3 else "")
            + ". Remove it there first.",
            "error",
        )
        return redirect(url_for("admin.media_library"))

    filename = media.filename
    delete_media(media)
    db.session.commit()
    flash(f"Deleted {filename}.", "notice")
    return redirect(url_for("admin.media_library"))


# ------------------------------------------------------------------ profile


@admin_bp.route("/profile", methods=["GET", "POST"])
def profile():
    member = current_user.profile
    if member is None:
        member = MemberProfile(user_id=current_user.id)
        db.session.add(member)
        db.session.commit()

    form = ProfileForm(obj=member if request.method == "GET" else None)

    if request.method == "GET":
        for index, link in enumerate(member.links or []):
            if index < len(form.links.entries):
                form.links.entries[index].form.text.data = link.get("label", "")
                form.links.entries[index].form.url.data = link.get("url", "")

    if form.validate_on_submit():
        member.display_name = (form.display_name.data or "").strip()
        member.public_role = (form.public_role.data or "").strip()
        member.bio_markdown = (form.bio_markdown.data or "").strip()
        member.bio_html = render_bio(member.bio_markdown)
        member.photo_id = form.photo_id.data or None
        member.links = [
            {"label": entry.form.text.data.strip(), "url": entry.form.url.data.strip()}
            for entry in form.links.entries
            if (entry.form.url.data or "").strip()
        ][: MemberProfile.MAX_LINKS]
        member.listed = bool(form.listed.data)
        db.session.commit()

        flash(
            "Your listing is live on the members page." if member.listed
            else "Profile saved. Your listing is off, so nothing is public.",
            "success",
        )
        return redirect(url_for("admin.profile"))

    return render_template(
        "admin/profile.html",
        form=form,
        member=member,
        media_items=search_media(),
    )


# ------------------------------------------------------------------ beliefs


def _renumber_principles() -> list[Principle]:
    """Close gaps so `position` is always 0..n-1 in display order."""
    ordered = Principle.ordered()
    for index, principle in enumerate(ordered):
        principle.position = index
    return ordered


@admin_bp.route("/beliefs")
@admin_required
def beliefs():
    return render_template(
        "admin/beliefs.html",
        principles=Principle.ordered(),
        heading_form=BeliefsHeadingForm(heading=get_setting("beliefs_heading")),
        new_form=PrincipleForm(formdata=None),
        confirm_form=ConfirmForm(),
    )


@admin_bp.route("/beliefs/heading", methods=["POST"])
@admin_required
def beliefs_heading():
    form = BeliefsHeadingForm()
    if form.validate_on_submit():
        set_setting("beliefs_heading", form.heading.data.strip())
        db.session.commit()
        flash("Section heading updated.", "success")
    else:
        flash("The section needs a heading.", "error")
    return redirect(url_for("admin.beliefs"))


@admin_bp.route("/beliefs/new", methods=["POST"])
@admin_required
def principle_new():
    form = PrincipleForm()
    if not form.validate_on_submit():
        flash("A principle needs something to say — add the statement itself.", "error")
        return redirect(url_for("admin.beliefs"))

    principle = Principle(
        position=len(Principle.ordered()),
        heading=form.heading.data.strip(),
        body=(form.body.data or "").strip(),
        updated_by_id=current_user.id,
    )
    db.session.add(principle)
    db.session.commit()
    flash("Principle added to the home page.", "success")
    return redirect(url_for("admin.beliefs"))


def _save_principle(principle: Principle, form: PrincipleForm) -> None:
    principle.heading = form.heading.data.strip()
    principle.body = (form.body.data or "").strip()
    principle.updated_by_id = current_user.id


@admin_bp.route("/beliefs/<int:principle_id>", methods=["POST"])
@admin_required
def principle_update(principle_id: int):
    principle = db.session.get(Principle, principle_id)
    if principle is None:
        abort(404)

    form = PrincipleForm()
    if not form.validate_on_submit():
        flash("A principle needs a statement. Nothing was changed.", "error")
        return redirect(url_for("admin.beliefs"))

    _save_principle(principle, form)
    db.session.commit()
    flash("Principle saved.", "success")
    return redirect(url_for("admin.beliefs"))


@admin_bp.route("/beliefs/<int:principle_id>/move/<direction>", methods=["POST"])
@admin_required
def principle_move(principle_id: int, direction: str):
    if direction not in ("up", "down"):
        abort(404)
    principle = db.session.get(Principle, principle_id)
    if principle is None:
        abort(404)

    # Reordering submits the row's own form, so keep any edits made alongside
    # it rather than silently dropping them.
    form = PrincipleForm()
    if form.validate_on_submit():
        _save_principle(principle, form)

    ordered = _renumber_principles()
    index = ordered.index(principle)
    swap_with = index - 1 if direction == "up" else index + 1
    if 0 <= swap_with < len(ordered):
        neighbour = ordered[swap_with]
        principle.position, neighbour.position = neighbour.position, principle.position
        db.session.commit()
        flash(f"Moved “{principle.heading}” {direction}.", "success")
    else:
        db.session.commit()

    return redirect(url_for("admin.beliefs"))


@admin_bp.route("/beliefs/<int:principle_id>/delete", methods=["POST"])
@admin_required
def principle_delete(principle_id: int):
    principle = db.session.get(Principle, principle_id)
    if principle is None:
        abort(404)
    if not ConfirmForm().validate_on_submit():
        abort(400)

    heading = principle.heading
    db.session.delete(principle)
    db.session.flush()
    _renumber_principles()
    db.session.commit()
    flash(f"Removed “{heading}” from the home page.", "notice")
    return redirect(url_for("admin.beliefs"))


# -------------------------------------------------------------------- users

USER_FILTER_KEYS = ("q", "role", "status", "listing")


def _user_list_url() -> str:
    """Back to the people list with the filters the action was taken from.

    The row forms put the current query string in their action, so these arrive
    in `request.args` on the POST. Only the known filter keys are carried over.
    """
    kept = {key: value for key, value in request.args.items() if key in USER_FILTER_KEYS and value}
    return url_for("admin.users", **kept)


@admin_bp.route("/users", methods=["GET", "POST"])
@admin_required
def users():
    form = UserForm()
    if form.validate_on_submit():
        email = form.email.data.strip().lower()
        if db.session.scalar(select(User).where(User.email == email)):
            flash(f"{email} already has an account.", "error")
        else:
            password = form.password.data or secrets.token_urlsafe(16)
            user = User(email=email, name=form.name.data.strip(), role=form.role.data, active=True)
            user.set_password(password)
            db.session.add(user)
            db.session.commit()
            if form.password.data:
                flash(f"Created {email}.", "success")
            else:
                flash(f"Created {email}. Temporary password: {password}", "success")
        return redirect(url_for("admin.users"))

    # Filters come from the query string; the create form above posts its own
    # `role` in the body, so the two never collide.
    role = (request.args.get("role") or "").strip()
    status = (request.args.get("status") or "").strip()
    listing = (request.args.get("listing") or "").strip()
    query = (request.args.get("q") or "").strip()

    stmt = select(User)
    if role in ROLES:
        stmt = stmt.where(User.role == role)
    if status == "active":
        stmt = stmt.where(User.active.is_(True))
    elif status == "inactive":
        stmt = stmt.where(User.active.is_(False))
    if listing == "listed":
        stmt = stmt.join(MemberProfile, MemberProfile.user_id == User.id).where(
            MemberProfile.listed.is_(True)
        )
    elif listing == "unlisted":
        # Accounts with no profile row at all count as not listed.
        stmt = stmt.outerjoin(MemberProfile, MemberProfile.user_id == User.id).where(
            or_(MemberProfile.listed.is_(False), MemberProfile.user_id.is_(None))
        )
    if query:
        like = f"%{query}%"
        stmt = stmt.where(or_(User.name.ilike(like), User.email.ilike(like)))

    filters = {"role": role, "status": status, "listing": listing, "q": query}
    active_filters = {key: value for key, value in filters.items() if value}

    return render_template(
        "admin/users.html",
        form=form,
        users=db.session.scalars(stmt.order_by(User.name)).all(),
        total_users=db.session.scalar(select(func.count()).select_from(User)) or 0,
        filters=filters,
        # Appended to the row actions so they come back to this same view.
        query_suffix=("?" + urlencode(active_filters)) if active_filters else "",
        confirm_form=ConfirmForm(),
    )


@admin_bp.route("/users/<int:user_id>/role", methods=["POST"])
@admin_required
def user_role(user_id: int):
    user = db.session.get(User, user_id)
    if user is None:
        abort(404)
    if not ConfirmForm().validate_on_submit():
        abort(400)
    role = request.form.get("role", "")
    if role not in ("admin", "editor", "author"):
        abort(400)
    if user.id == current_user.id and role != ROLE_ADMIN:
        flash("You cannot remove your own admin role — ask another admin.", "error")
        return redirect(_user_list_url())
    user.role = role
    db.session.commit()
    flash(f"{user.name} is now {user.role_label.lower()}.", "success")
    return redirect(_user_list_url())


@admin_bp.route("/users/<int:user_id>/active", methods=["POST"])
@admin_required
def user_active(user_id: int):
    user = db.session.get(User, user_id)
    if user is None:
        abort(404)
    if not ConfirmForm().validate_on_submit():
        abort(400)
    if user.id == current_user.id:
        flash("You cannot deactivate your own account.", "error")
        return redirect(_user_list_url())
    user.active = not user.active
    db.session.commit()
    # Deactivating also removes them from the members page: the directory
    # requires an active account.
    flash(
        f"{user.name} deactivated — they can no longer sign in, and any listing is hidden."
        if not user.active
        else f"{user.name} reactivated.",
        "notice",
    )
    return redirect(_user_list_url())


@admin_bp.route("/users/<int:user_id>/unlist", methods=["POST"])
@admin_required
def user_unlist(user_id: int):
    """Moderation: an admin can hide a listing, but can never switch one on."""
    user = db.session.get(User, user_id)
    if user is None or user.profile is None:
        abort(404)
    if not ConfirmForm().validate_on_submit():
        abort(400)
    user.profile.listed = False
    db.session.commit()
    flash(f"{user.name} removed from the members page. Only they can list themselves again.", "notice")
    return redirect(_user_list_url())
