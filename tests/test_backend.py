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


def test_a_concurrent_rewrite_of_the_same_text_is_never_overwritten(client, editor, login, app):
    """Both rewrote the one line there is, so the merge cannot decide for them."""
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
    assert b"while you were editing" in response.data
    _db.session.refresh(article)
    assert article.body_markdown == "Their careful rewrite."  # nothing overwritten

    # Both versions come back in the draft for the writer to settle.
    returned = response.data.decode()
    assert "Their careful rewrite." in returned
    assert "My version, written from the old text." in returned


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


# ------------------------------------------------------- people list filters


def seed_people(client, admin, login):
    """An admin plus one of each role, one deactivated, one listed."""
    editor = make_user("wren@agora.test", "Wren Editor", "editor")
    author = make_user("ari@agora.test", "Ari Author", "author")
    retired = make_user("ret@agora.test", "Retired Person", "author", active=False)

    from app.models import MemberProfile

    _db.session.add(MemberProfile(user_id=editor.id, display_name="Wren", listed=True))
    _db.session.add(MemberProfile(user_id=author.id, display_name="Ari", listed=False))
    _db.session.commit()
    login(admin)
    return editor, author, retired


def test_people_list_filters_by_role(client, admin, login):
    seed_people(client, admin, login)

    # Match on emails: the signed-in admin's *name* also appears in the header.
    body = client.get("/admin/users?role=editor").data
    assert b"wren@agora.test" in body
    assert b"ari@agora.test" not in body
    assert b"admin@agora.test" not in body


def test_people_list_filters_by_active_status(client, admin, login):
    seed_people(client, admin, login)

    active = client.get("/admin/users?status=active").data
    assert b"Wren Editor" in active
    assert b"Retired Person" not in active

    inactive = client.get("/admin/users?status=inactive").data
    assert b"Retired Person" in inactive
    assert b"Wren Editor" not in inactive


def test_people_list_filters_by_members_page_listing(client, admin, login):
    seed_people(client, admin, login)

    listed = client.get("/admin/users?listing=listed").data
    assert b"Wren Editor" in listed
    assert b"Ari Author" not in listed

    # Accounts with no profile row at all count as not listed.
    unlisted = client.get("/admin/users?listing=unlisted").data
    assert b"Ari Author" in unlisted
    assert b"Retired Person" in unlisted
    assert b"Wren Editor" not in unlisted


def test_people_filters_combine_and_search_matches_name_or_email(client, admin, login):
    seed_people(client, admin, login)

    both = client.get("/admin/users?role=author&status=inactive").data
    assert b"Retired Person" in both
    assert b"Ari Author" not in both

    assert b"Wren Editor" in client.get("/admin/users?q=wren").data
    assert b"Wren Editor" in client.get("/admin/users?q=wren@agora").data
    assert b"Wren Editor" not in client.get("/admin/users?q=nobody").data


def test_no_matches_offers_a_way_back(client, admin, login):
    seed_people(client, admin, login)
    response = client.get("/admin/users?q=nobody-by-that-name")
    assert b"No accounts match those filters" in response.data


def test_row_actions_return_to_the_filtered_view(client, admin, login):
    editor, _, _ = seed_people(client, admin, login)

    response = client.post(
        f"/admin/users/{editor.id}/role?role=editor&status=active",
        data={"role": "author"},
    )
    # The POST body sets the role; the query string only decides where we land.
    assert _db.session.get(User, editor.id).role == "author"
    location = response.headers["Location"]
    assert "role=editor" in location and "status=active" in location


def test_unknown_filter_values_are_ignored_rather_than_erroring(client, admin, login):
    seed_people(client, admin, login)
    response = client.get("/admin/users?role=wizard&status=maybe&listing=perhaps")
    assert response.status_code == 200
    assert b"Ada Admin" in response.data  # falls back to showing everyone


# ------------------------------------------------- merging concurrent edits


ARTICLE_BODY = "The assembly met on Tuesday.\n\nTurnout was higher than last year.\n\nThe vote passed."


def save_article(client, article, body=None, title=None, excerpt="", base_version=None, status=STATUS_DRAFT):
    return client.post(
        f"/admin/articles/{article.id}/edit",
        data={
            "title": title if title is not None else article.title,
            "slug": article.slug,
            "excerpt": excerpt,
            "body_markdown": body if body is not None else article.body_markdown,
            "category": "Politics",
            "status": status,
            "note": "",
            "base_version": str(base_version if base_version is not None else article.current_version),
        },
        follow_redirects=True,
    )


def article_edited_by_someone_else(article, body=None, title=None, excerpt=None):
    """Simulate a concurrent save landing in the database."""
    other = _db.session.scalar(select(User).where(User.email == "wren@agora.test"))
    if other is None:
        other = make_user("wren@agora.test", "Wren Editor", "editor")
    if body is not None:
        article.body_markdown = body
    if title is not None:
        article.title = title
    if excerpt is not None:
        article.excerpt = excerpt
    article.current_version += 1
    article.updated_by_id = other.id
    _db.session.add(
        ArticleRevision(
            article_id=article.id, version=article.current_version, title=article.title,
            excerpt=article.excerpt, body_markdown=article.body_markdown, edited_by_id=other.id,
        )
    )
    _db.session.commit()
    return other


def test_edits_to_different_paragraphs_merge_and_save(client, editor, login):
    login(editor)
    create_article(client, body_markdown=ARTICLE_BODY)
    article = _db.session.scalar(select(Article))
    stale = article.current_version

    article_edited_by_someone_else(article, body=ARTICLE_BODY.replace("The vote passed.", "The vote passed 9-2."))

    response = save_article(
        client, article,
        body=ARTICLE_BODY.replace("The assembly met on Tuesday.", "The assembly met on Tuesday evening."),
        base_version=stale,
    )

    assert b"Merged Wren Editor" in response.data
    _db.session.refresh(article)
    # Both edits survive, and it actually saved.
    assert "Tuesday evening" in article.body_markdown
    assert "9-2" in article.body_markdown
    assert "<<<<<<<" not in article.body_markdown


def test_a_merged_save_records_where_it_came_from(client, editor, login):
    login(editor)
    create_article(client, body_markdown=ARTICLE_BODY)
    article = _db.session.scalar(select(Article))
    stale = article.current_version
    article_edited_by_someone_else(article, body=ARTICLE_BODY + "\n\nAn extra line.")

    save_article(client, article, body="A new opening.\n\n" + ARTICLE_BODY, base_version=stale)

    _db.session.refresh(article)
    assert "Merged with v" in article.revisions[0].note


def test_editing_only_the_excerpt_does_not_collide_with_a_body_edit(client, editor, login):
    """The old counter-based lock cried conflict here; field comparison does not."""
    login(editor)
    create_article(client, body_markdown=ARTICLE_BODY)
    article = _db.session.scalar(select(Article))
    stale = article.current_version

    article_edited_by_someone_else(article, excerpt="Their sharper summary.")

    response = save_article(
        client, article, body=ARTICLE_BODY + "\n\nA new closing paragraph.", base_version=stale
    )

    assert b"Merged Wren Editor" in response.data
    _db.session.refresh(article)
    assert "A new closing paragraph." in article.body_markdown
    assert article.excerpt == "Their sharper summary."  # theirs kept, we never touched it


def test_overlapping_rewrites_are_handed_back_with_both_versions(client, editor, login):
    login(editor)
    create_article(client, body_markdown=ARTICLE_BODY)
    article = _db.session.scalar(select(Article))
    stale = article.current_version
    before = article.current_version

    article_edited_by_someone_else(article, body=ARTICLE_BODY.replace("Turnout was higher than last year.", "Turnout rose."))

    response = client.post(
        f"/admin/articles/{article.id}/edit",
        data={
            "title": article.title, "slug": article.slug, "excerpt": "",
            "body_markdown": ARTICLE_BODY.replace("Turnout was higher than last year.", "Turnout climbed."),
            "category": "Politics", "status": STATUS_DRAFT, "note": "",
            "base_version": str(stale),
        },
    )

    assert response.status_code == 200
    body = response.data.decode()
    # Nothing saved, and the editor is handed a draft containing both.
    assert "Turnout rose." in body and "Turnout climbed." in body
    assert "&lt;&lt;&lt;&lt;&lt;&lt;&lt;" in body or "<<<<<<<" in body
    _db.session.refresh(article)
    assert article.body_markdown == ARTICLE_BODY.replace("Turnout was higher than last year.", "Turnout rose.")


def test_saving_the_resolved_merge_keeps_both_sides(client, editor, login):
    """The follow-up save must not quietly drop the other person's work."""
    login(editor)
    create_article(client, body_markdown=ARTICLE_BODY)
    article = _db.session.scalar(select(Article))
    stale = article.current_version

    theirs = ARTICLE_BODY.replace("The vote passed.", "The vote passed 9-2.")
    article_edited_by_someone_else(article, body=theirs)

    # First attempt merges cleanly; simulate the writer then saving again.
    save_article(client, article, body=ARTICLE_BODY.replace("Turnout was higher than last year.", "Turnout doubled."),
                 base_version=stale)

    _db.session.refresh(article)
    assert "9-2" in article.body_markdown
    assert "Turnout doubled." in article.body_markdown


def test_both_retitling_keeps_yours_and_shows_theirs(client, editor, login):
    login(editor)
    create_article(client, body_markdown=ARTICLE_BODY)
    article = _db.session.scalar(select(Article))
    stale = article.current_version

    article_edited_by_someone_else(article, title="Their headline")

    response = client.post(
        f"/admin/articles/{article.id}/edit",
        data={
            "title": "My headline", "slug": article.slug, "excerpt": "",
            "body_markdown": article.body_markdown, "category": "Politics",
            "status": STATUS_DRAFT, "note": "", "base_version": str(stale),
        },
    )

    body = response.data.decode()
    assert "You both changed the title" in body
    assert "Their headline" in body
    _db.session.refresh(article)
    assert article.title == "Their headline"  # nothing saved


def test_conflict_markers_cannot_be_published(client, editor, login):
    login(editor)
    create_article(client, body_markdown=ARTICLE_BODY)
    article = _db.session.scalar(select(Article))

    marked = "Intro.\n\n<<<<<<< Your version\nmine\n=======\ntheirs\n>>>>>>> Wren's version (v2)"
    response = save_article(client, article, body=marked, status=STATUS_PUBLISHED)

    assert b"Settle them before publishing" in response.data
    _db.session.refresh(article)
    assert article.status != STATUS_PUBLISHED
    assert "<<<<<<<" not in article.body_markdown  # the save was refused outright


def test_conflict_markers_may_be_saved_as_a_draft(client, editor, login):
    login(editor)
    create_article(client, body_markdown=ARTICLE_BODY)
    article = _db.session.scalar(select(Article))

    marked = "Intro.\n\n<<<<<<< Your version\nmine\n=======\ntheirs\n>>>>>>> Wren's version (v2)"
    response = save_article(client, article, body=marked, status=STATUS_DRAFT)

    assert b"unresolved conflict markers" in response.data
    _db.session.refresh(article)
    assert "<<<<<<<" in article.body_markdown  # work in progress is allowed


# ------------------------------------------------------- the writing guide


def test_the_editor_links_to_the_formatting_guide(client, editor, login):
    """A first-time writer needs the link where they are typing."""
    login(editor)
    page = client.get("/admin/articles/new").data.decode()
    assert "/admin/help/markdown" in page
    assert "How to write it" in page


def test_the_guide_renders_its_examples_through_the_real_pipeline(client, editor, login):
    login(editor)
    page = client.get("/admin/help/markdown").data.decode()

    assert "Formatting" in page
    # Source and rendered output sit side by side.
    assert "## The vote, line by line" in page
    assert "<h2>The vote, line by line</h2>" in page
    # The chart example is a real chart, not a picture of one.
    assert 'class="chart"' in page
    assert "chart-fallback" in page
    # Outbound links in the examples carry the same rel the site applies.
    assert 'rel="nofollow noopener noreferrer"' in page


def test_the_guide_needs_a_session(client):
    assert client.get("/admin/help/markdown").status_code == 302


def test_the_guide_works_before_anything_has_been_uploaded(client, editor, login):
    """The image example falls back to a shipped file on an empty library."""
    login(editor)
    page = client.get("/admin/help/markdown").data.decode()
    assert "<figcaption>" in page
    assert "/static/img/post-landscape-1.jpg" in page


def test_the_guide_shows_a_real_upload_when_one_exists(client, editor, login, app):
    login(editor)
    media, _ = process_upload(png_bytes(), "rally.png", alt_text="Members outside the statehouse")
    _db.session.commit()

    page = client.get("/admin/help/markdown").data.decode()
    assert f"/media/{media.id}/rally.png" in page
    assert "Members outside the statehouse" in page


def test_rerender_repairs_stored_html_without_touching_the_article(client, editor, login, app):
    """body_html is derived, so a render fix reaches saved text through this."""
    login(editor)
    create_article(client, body_markdown="![Europe's Guide](/media/8/a.jpg)")
    article = _db.session.scalar(select(Article))

    article.body_html = "<p>stale &amp;#x27;</p>"
    _db.session.commit()
    # Captured after the setup edit, so only the rerender is under test.
    version, updated, edited_by = article.current_version, article.updated_at, article.updated_by_id
    revisions = len(article.revisions)

    result = app.test_cli_runner().invoke(args=["rerender"])
    assert "Re-rendered 1 of 1" in result.output

    _db.session.refresh(article)
    assert "<figcaption>Europe's Guide</figcaption>" in article.body_html
    assert "&amp;#x27;" not in article.body_html
    # Nothing else moved: no new version, no revision, no edit trail.
    assert article.current_version == version
    assert article.updated_at == updated
    assert article.updated_by_id == edited_by
    assert len(article.revisions) == revisions
