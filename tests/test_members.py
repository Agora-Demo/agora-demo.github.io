"""The members page: opt-in, member-owned, and nobody else's to switch on."""

from __future__ import annotations

from sqlalchemy import select

from app.extensions import db as _db
from app.media import process_upload
from app.models import MemberProfile

from .conftest import png_bytes

PROFILE = {
    "display_name": "Meridian",
    "public_role": "Ballot-access research",
    "bio_markdown": "Public work, **private** name.",
    "photo_id": "",
    "links-0-text": "Research site",
    "links-0-url": "https://example.org",
    "links-1-text": "",
    "links-1-url": "",
    "links-2-text": "",
    "links-2-url": "",
    "links-3-text": "",
    "links-3-url": "",
    "links-4-text": "",
    "links-4-url": "",
}


def save_profile(client, **overrides):
    data = dict(PROFILE)
    data.update(overrides)
    return client.post("/admin/profile", data=data, follow_redirects=True)


def test_a_new_profile_is_not_listed_and_the_page_stays_empty(client, author, login):
    login(author)
    client.get("/admin/profile")

    profile = _db.session.scalar(select(MemberProfile))
    assert profile.listed is False

    page = client.get("/members/")
    assert b"Nobody has switched on a listing yet" in page.data


def test_saving_without_the_toggle_keeps_the_member_off_the_page(client, author, login):
    login(author)
    save_profile(client)  # no `listed` key at all

    assert _db.session.scalar(select(MemberProfile)).listed is False
    assert b"Meridian" not in client.get("/members/").data


def test_switching_the_listing_on_publishes_exactly_what_the_member_wrote(client, author, login):
    login(author)
    save_profile(client, listed="y")

    page = client.get("/members/")
    assert b"Meridian" in page.data
    assert b"Ballot-access research" in page.data
    assert b"<strong>private</strong>" in page.data
    assert b"Research site" in page.data
    assert b'rel="me nofollow noopener"' in page.data
    # The account name is never shown in place of the chosen alias.
    assert b"Ari Author" not in page.data


def test_a_member_without_a_photo_gets_a_monogram(client, author, login):
    login(author)
    save_profile(client, listed="y")

    profile = _db.session.scalar(select(MemberProfile))
    assert profile.photo is None
    assert profile.monogram == "M"
    assert b">M<" in client.get("/members/").data


def test_a_photo_is_rendered_with_responsive_sources(client, author, login, app):
    login(author)
    media, _ = process_upload(png_bytes(1600, 2000), "portrait.png")
    _db.session.commit()

    save_profile(client, listed="y", photo_id=str(media.id))
    page = client.get("/members/").data.decode()
    assert f"/media/{media.id}/portrait.png" in page
    assert "srcset=" in page
    assert "grayscale" in page


def test_listing_requires_a_name_to_show(client, author, login):
    login(author)
    response = save_profile(client, display_name="", listed="y")

    assert b"Add the name or alias you want shown" in response.data
    assert _db.session.scalar(select(MemberProfile)).listed is False


def test_links_must_be_https_and_are_capped_at_five(client, author, login):
    login(author)

    refused = save_profile(client, **{"links-0-url": "http://insecure.example"})
    assert b"Links must start with https://" in refused.data

    save_profile(
        client,
        listed="y",
        **{f"links-{i}-text": f"Link {i}" for i in range(5)},
        **{f"links-{i}-url": f"https://example.org/{i}" for i in range(5)},
    )
    assert len(_db.session.scalar(select(MemberProfile)).links) == 5


def test_a_link_without_a_label_is_refused(client, author, login):
    login(author)
    response = save_profile(client, **{"links-0-text": "", "links-0-url": "https://example.org"})
    assert b"Give every link a label" in response.data


def test_deactivating_an_account_hides_its_listing_immediately(client, author, admin, login):
    login(author)
    save_profile(client, listed="y")
    assert b"Meridian" in client.get("/members/").data
    client.post("/admin/logout")

    login(admin)
    client.post(f"/admin/users/{author.id}/active", data={}, follow_redirects=True)

    assert b"Meridian" not in client.get("/members/").data
    # The member's own choice is untouched: reactivating restores the listing.
    assert _db.session.scalar(select(MemberProfile)).listed is True
    client.post(f"/admin/users/{author.id}/active", data={}, follow_redirects=True)
    assert b"Meridian" in client.get("/members/").data


def test_an_admin_can_unlist_someone_but_has_no_way_to_list_them(client, author, admin, login, app):
    login(author)
    save_profile(client, listed="y")
    client.post("/admin/logout")

    login(admin)
    client.post(f"/admin/users/{author.id}/unlist", data={}, follow_redirects=True)
    assert _db.session.scalar(select(MemberProfile)).listed is False

    # There is no route that switches another member's listing on — only
    # /admin/profile does that, and it always acts on the signed-in user.
    routes = {rule.rule for rule in app.url_map.iter_rules()}
    assert "/admin/users/<int:user_id>/list" not in routes

    profile_page = client.get("/admin/profile")
    assert profile_page.status_code == 200
    assert _db.session.scalar(select(MemberProfile).where(MemberProfile.user_id == admin.id)) is not None
    assert _db.session.scalar(select(MemberProfile).where(MemberProfile.user_id == author.id)).listed is False


def test_the_role_filter_counts_only_listed_members(client, author, editor, login):
    login(author)
    save_profile(client, listed="y", public_role="Poll monitor")
    client.post("/admin/logout")

    login(editor)
    save_profile(client, display_name="Rook", listed="", public_role="Poll monitor")

    page = client.get("/members/?role=Poll+monitor")
    assert b"Meridian" in page.data
    assert b"Rook" not in page.data
