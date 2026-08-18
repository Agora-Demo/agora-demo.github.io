"""The public site: what is visible, what redirects, and what the feeds carry."""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import select

from app.extensions import db as _db
from app.markdown import render_markdown
from app.models import Article, Category, STATUS_DRAFT, STATUS_PUBLISHED, Subscriber


def make_article(**overrides) -> Article:
    body = overrides.pop("body_markdown", "The assembly met on Tuesday.")
    defaults = {
        "slug": "fair-maps",
        "title": "Fair maps in three states",
        "excerpt": "What the ruling changes.",
        "body_markdown": body,
        "body_html": render_markdown(body),
        "status": STATUS_PUBLISHED,
        "published_at": datetime(2026, 3, 4, 9, 0, tzinfo=timezone.utc),
        "legacy_url": "/2026/03/04/fair-maps/",
        "current_version": 1,
    }
    defaults.update(overrides)
    article = Article(**defaults)
    _db.session.add(article)
    _db.session.commit()
    return article


def test_healthz_answers_without_touching_the_database(client):
    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.data == b"ok"


def test_home_lists_published_dispatches(client, app):
    make_article()
    response = client.get("/")
    assert b"Fair maps in three states" in response.data
    assert b"Democracy" in response.data  # the manifesto hero survives the port


def test_drafts_are_invisible_to_the_public_but_previewable_when_signed_in(client, editor, login, app):
    make_article(status=STATUS_DRAFT, published_at=None)

    assert client.get("/dispatches/fair-maps/").status_code == 404
    assert b"Fair maps" not in client.get("/dispatches/").data

    login(editor)
    response = client.get("/dispatches/fair-maps/")
    assert response.status_code == 200
    assert b"Preview" in response.data


def test_deleted_articles_are_gone_from_the_public_site(client, app):
    article = make_article()
    article.deleted_at = datetime.now(timezone.utc)
    _db.session.commit()

    assert client.get("/dispatches/fair-maps/").status_code == 404


def test_old_jekyll_permalinks_redirect_permanently(client, app):
    make_article()
    response = client.get("/2026/03/04/fair-maps/")
    assert response.status_code == 301
    assert response.headers["Location"] == "/dispatches/fair-maps/"


def test_unknown_legacy_permalink_is_a_404_not_a_redirect_loop(client, app):
    assert client.get("/2020/01/01/never-existed/").status_code == 404


def test_category_pages_filter_and_unknown_categories_404(client, app):
    category = Category(name="Politics", slug="politics")
    _db.session.add(category)
    _db.session.commit()
    make_article(category_id=category.id)
    make_article(slug="other", title="Something else", legacy_url=None)

    response = client.get("/category/politics/")
    assert b"Fair maps in three states" in response.data
    assert b"Something else" not in response.data
    assert client.get("/category/nope/").status_code == 404


def test_feed_carries_published_articles_with_absolute_links(client, app):
    make_article()
    make_article(slug="hidden", title="Not yet", status=STATUS_DRAFT, published_at=None, legacy_url=None)

    body = client.get("/feed.xml").data.decode()
    assert "<rss version=\"2.0\"" in body
    assert "http://localhost/dispatches/fair-maps/" in body
    assert "Not yet" not in body


def test_charts_reach_feed_readers_as_numbers(client, app):
    make_article(body_markdown="```chart\ntype: bar\nx: [A]\nseries:\n  - name: S\n    data: [7]\n```")
    body = client.get("/feed.xml").data.decode()
    assert "chart-fallback" in body
    assert "7" in body


def test_sitemap_and_robots_point_at_the_configured_site_url(client, app):
    make_article()

    sitemap = client.get("/sitemap.xml").data.decode()
    assert "http://localhost/dispatches/fair-maps/" in sitemap
    assert "http://localhost/members/" in sitemap

    robots = client.get("/robots.txt").data.decode()
    assert "Disallow: /admin/" in robots
    assert "Sitemap: http://localhost/sitemap.xml" in robots


def test_article_page_carries_seo_metadata(client, app):
    make_article()
    body = client.get("/dispatches/fair-maps/").data.decode()
    assert '<link rel="canonical" href="http://localhost/dispatches/fair-maps/"' in body
    assert '"@type": "NewsArticle"' in body
    assert 'property="og:type" content="article"' in body


def test_join_form_stores_a_subscriber_once(client, app):
    for _ in range(2):
        response = client.post("/subscribe", data={"email": "Someone@Example.org"}, follow_redirects=True)
    assert b"You&#39;re on the list" in response.data or b"on the list" in response.data

    subscribers = _db.session.scalars(select(Subscriber)).all()
    assert [s.email for s in subscribers] == ["someone@example.org"]


def test_a_bad_address_is_rejected_with_a_readable_message(client, app):
    response = client.post("/subscribe", data={"email": "not-an-address"}, follow_redirects=True)
    assert b"does not look like an email address" in response.data
    assert _db.session.scalars(select(Subscriber)).all() == []


def test_missing_pages_render_the_designed_404(client, app):
    response = client.get("/nowhere/")
    assert response.status_code == 404
    assert b"Not" in response.data and b"found" in response.data


def test_security_headers_are_set(client, app):
    headers = client.get("/").headers
    assert "Content-Security-Policy" in headers
    assert "script-src 'self'" in headers["Content-Security-Policy"]
    assert headers["X-Content-Type-Options"] == "nosniff"
