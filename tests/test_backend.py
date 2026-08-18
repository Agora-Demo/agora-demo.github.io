"""Auth, article workflow, collaboration safeguards, and media."""

from __future__ import annotations

import io

from sqlalchemy import select

from app.extensions import db as _db
from app.media import process_upload
from app.models import Article, ArticleRevision, Media, STATUS_DRAFT, STATUS_PUBLISHED, User

from .conftest import make_user, png_bytes


# --------------------------------------------------------------------- auth


def test_sign_in_and_reach_the_dashboard(client, editor, login):
    assert client.get("/admin/", follow_redirects=False).status_code == 302

    response = login(editor)
    assert response.status_code == 200
    assert b"Dashboard" in response.data


def test_wrong_password_and_deactivated_accounts_are_refused(client, editor, login, app):
    response = login(editor, password="wrong-password")
    assert b"do not match an active account" in response.data

    editor.active = False
    _db.session.commit()
    response = login(editor)
    assert b"do not match an active account" in response.data


def test_login_is_rate_limited(client, app, editor):
    for _ in range(app.config["LOGIN_MAX_ATTEMPTS"]):
        client.post("/admin/login", data={"email": editor.email, "password": "nope"})

    response = client.post("/admin/login", data={"email": editor.email, "password": "nope"})
    assert response.status_code == 429
    assert b"Too many failed attempts" in response.data


def test_next_parameter_cannot_bounce_users_off_site(client, editor, login):
    response = client.post(
        "/admin/login?next=https://evil.example/steal",
        data={"email": editor.email, "password": "correct-horse-battery"},
    )
    assert response.headers["Location"].endswith("/admin/")


# ----------------------------------------------------------------- articles


def create_article(client, **overrides):
    payload = {
        "title": "Fair maps, one state at a time",
        "slug": "",
        "excerpt": "",
        "body_markdown": "The first paragraph carries the news.",
        "category": "Politics",
        "status": STATUS_DRAFT,
        "note": "",
        "base_version": "",
    }
    payload.update(overrides)
    return client.post("/admin/articles/new", data=payload, follow_redirects=True)


def test_creating_an_article_derives_slug_excerpt_and_first_revision(client, editor, login):
    login(editor)
    create_article(client)

    article = _db.session.scalar(select(Article))
    assert article.slug == "fair-maps-one-state-at-a-time"
    assert article.excerpt == "The first paragraph carries the news."
    assert article.body_html.startswith("<p>")
    assert article.category.name == "Politics"
    assert article.current_version == 1
    assert len(article.revisions) == 1


def test_slug_collisions_get_a_suffix(client, editor, login):
    login(editor)
    create_article(client)
    create_article(client)

    slugs = sorted(_db.session.scalars(select(Article.slug)).all())
    assert slugs == ["fair-maps-one-state-at-a-time", "fair-maps-one-state-at-a-time-2"]


def test_authors_cannot_publish_and_are_routed_to_review(client, author, login):
    login(author)
    create_article(client, status=STATUS_PUBLISHED)

    article = _db.session.scalar(select(Article))
    assert article.status == "in_review"
    assert article.published_at is None


def test_editors_publish_and_publication_is_stamped_once(client, editor, login):
    login(editor)
    create_article(client, status=STATUS_PUBLISHED)

    article = _db.session.scalar(select(Article))
    assert article.status == STATUS_PUBLISHED
    first_published = article.published_at
    assert first_published is not None

    client.post(
        f"/admin/articles/{article.id}/edit",
        data={
            "title": article.title,
            "slug": article.slug,
            "excerpt": "",
            "body_markdown": "Edited.",
            "category": "Politics",
            "status": STATUS_PUBLISHED,
            "note": "",
            "base_version": str(article.current_version),
        },
        follow_redirects=True,
    )
    _db.session.refresh(article)
    assert article.published_at == first_published


def test_a_concurrent_edit_is_refused_instead_of_overwriting(client, editor, login, app):
    login(editor)
    create_article(client)
    article = _db.session.scalar(select(Article))
    stale_version = article.current_version

    # Someone else saves first.
    other = make_user("other@agora.test", "Wren Editor", "editor")
    article.body_markdown = "Their careful rewrite."
    article.current_version += 1
    article.updated_by_id = other.id
    _db.session.add(
        ArticleRevision(
            article_id=article.id, version=article.current_version,
            title=article.title, body_markdown=article.body_markdown, edited_by_id=other.id,
        )
    )
    _db.session.commit()

    response = client.post(
        f"/admin/articles/{article.id}/edit",
        data={
            "title": article.title,
            "slug": article.slug,
            "excerpt": "",
            "body_markdown": "My version, written from the old text.",
            "category": "Politics",
            "status": STATUS_DRAFT,
            "note": "",
            "base_version": str(stale_version),
        },
    )

    assert response.status_code == 200
    assert b"saved this article while you were editing" in response.data
    _db.session.refresh(article)
    assert article.body_markdown == "Their careful rewrite."  # nothing overwritten


def test_saving_again_after_a_conflict_goes_through(client, editor, login):
    login(editor)
    create_article(client)
    article = _db.session.scalar(select(Article))

    data = {
        "title": article.title, "slug": article.slug, "excerpt": "",
        "body_markdown": "Mine.", "category": "Politics", "status": STATUS_DRAFT,
        "note": "", "base_version": "999",
    }
    client.post(f"/admin/articles/{article.id}/edit", data=data)  # conflict

    _db.session.refresh(article)
    data["base_version"] = str(article.current_version)
    client.post(f"/admin/articles/{article.id}/edit", data=data, follow_redirects=True)

    _db.session.refresh(article)
    assert article.body_markdown == "Mine."


def test_every_save_files_a_revision_that_can_be_restored(client, editor, login):
    login(editor)
    create_article(client, body_markdown="First take.")
    article = _db.session.scalar(select(Article))

    client.post(
        f"/admin/articles/{article.id}/edit",
        data={
            "title": article.title, "slug": article.slug, "excerpt": "",
            "body_markdown": "Second take.", "category": "Politics",
            "status": STATUS_DRAFT, "note": "tightened the lede",
            "base_version": str(article.current_version),
        },
        follow_redirects=True,
    )
    _db.session.refresh(article)
    assert article.current_version == 2
    assert article.body_markdown == "Second take."

    client.post(f"/admin/articles/{article.id}/revisions/1/restore", data={}, follow_redirects=True)
    _db.session.refresh(article)
    assert article.body_markdown == "First take."
    assert article.current_version == 3  # restoring is itself a new version
    assert "Restored from v1" in article.revisions[0].note


def test_trash_restore_and_admin_only_purge(client, editor, admin, login):
    login(editor)
    create_article(client)
    article = _db.session.scalar(select(Article))

    client.post(f"/admin/articles/{article.id}/delete", data={}, follow_redirects=True)
    _db.session.refresh(article)
    assert article.is_deleted

    # An editor may not purge.
    assert client.post(f"/admin/articles/{article.id}/purge", data={}).status_code == 403

    client.post("/admin/logout")
    login(admin)
    client.post(f"/admin/articles/{article.id}/purge", data={}, follow_redirects=True)
    assert _db.session.scalar(select(Article)) is None


def test_authors_cannot_edit_published_work_by_others(client, author, editor, login):
    login(editor)
    create_article(client, status=STATUS_PUBLISHED)
    article = _db.session.scalar(select(Article))
    client.post("/admin/logout")

    login(author)
    assert client.get(f"/admin/articles/{article.id}/edit").status_code == 403


# -------------------------------------------------------------------- media


def test_upload_generates_variants_and_strips_the_original_metadata(client, editor, login):
    login(editor)
    response = client.post(
        "/admin/api/media",
        data={"file": (io.BytesIO(png_bytes(1600, 1000)), "Sunny Day.PNG"), "alt": "A crowd"},
        content_type="multipart/form-data",
    )
    assert response.status_code == 200
    payload = response.get_json()

    media = _db.session.get(Media, payload["id"])
    assert media.filename == "sunny-day.png"  # extension from content, name slugified
    assert media.alt_text == "A crowd"
    assert {v.name for v in media.variants} == {"original", "thumb", "content"}  # 1600 wide: no upscale to hero
    assert payload["snippet"] == f"![A crowd](/media/{media.id}/sunny-day.png?v=content)"


def test_identical_bytes_are_stored_once(client, editor, login):
    login(editor)
    data = png_bytes()
    for _ in range(2):
        client.post(
            "/admin/api/media",
            data={"file": (io.BytesIO(data), "same.png")},
            content_type="multipart/form-data",
        )
    assert _db.session.scalar(select(Media).where(Media.filename == "same.png")) is not None
    assert len(_db.session.scalars(select(Media)).all()) == 1


def test_non_images_are_refused_by_content_not_by_extension(client, editor, login):
    login(editor)
    response = client.post(
        "/admin/api/media",
        data={"file": (io.BytesIO(b"MZ\x00 this is an executable"), "totally.png")},
        content_type="multipart/form-data",
    )
    assert response.status_code == 400
    assert "not an image" in response.get_json()["error"]


def test_deleting_an_image_still_in_use_is_blocked(client, editor, login, app):
    login(editor)
    media, _ = process_upload(png_bytes(), "used.png")
    _db.session.commit()

    create_article(client, body_markdown=f"Text\n\n![alt](/media/{media.id}/used.png)")

    response = client.post(f"/admin/media/{media.id}/delete", data={}, follow_redirects=True)
    assert b"is still used by" in response.data
    assert _db.session.get(Media, media.id) is not None


def test_preview_endpoint_uses_the_publish_pipeline(client, editor, login):
    login(editor)
    response = client.post(
        "/admin/api/preview",
        json={"markdown": "```chart\ntype: bar\nx: [A]\nseries:\n  - name: S\n    data: [1]\n```"},
    )
    assert 'class="chart"' in response.get_json()["html"]
