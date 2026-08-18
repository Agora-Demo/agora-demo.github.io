"""The editable "What we hold to be true" section."""

from __future__ import annotations

from sqlalchemy import select

from app.extensions import db as _db
from app.models import Principle, SiteSetting, get_setting


def add_principles(*headings) -> list[Principle]:
    rows = [
        Principle(position=index, heading=heading, body=f"Because {heading.lower()}")
        for index, heading in enumerate(headings)
    ]
    _db.session.add_all(rows)
    _db.session.commit()
    return rows


# ------------------------------------------------------------- the home page


def test_the_home_page_renders_principles_from_the_database(client, app):
    add_principles("Every vote is counted.", "Power answers to people.")

    body = client.get("/").data.decode()
    assert "Every vote is counted." in body
    assert "Power answers to people." in body
    assert "02 principles" in body  # count follows the data
    assert "What we hold to be true" in body  # default heading


def test_the_numbering_follows_the_stored_order(client, app):
    add_principles("First one.", "Second one.")

    body = client.get("/").data.decode()
    assert body.index("01") < body.index("First one.")
    assert body.index("Second one.") > body.index("First one.")


def test_one_principle_reads_in_the_singular(client, app):
    add_principles("The only one.")
    assert b"01 principle<" in client.get("/").data


def test_the_section_disappears_when_there_are_no_principles(client, app):
    body = client.get("/").data.decode()
    assert "What we hold to be true" not in body
    assert 'id="believe"' not in body


def test_the_manifesto_button_is_gone_and_join_remains(client, app):
    body = client.get("/").data.decode()
    assert "Read the manifesto" not in body
    assert "Join the assembly" in body


# ----------------------------------------------------------------- the admin


def test_only_admins_reach_the_beliefs_editor(client, editor, admin, login):
    login(editor)
    assert client.get("/admin/beliefs").status_code == 403
    client.post("/admin/logout")

    login(admin)
    assert client.get("/admin/beliefs").status_code == 200


def test_an_admin_edits_a_principle_and_the_home_page_follows(client, admin, login):
    principle = add_principles("Old wording.")[0]
    login(admin)

    client.post(
        f"/admin/beliefs/{principle.id}",
        data={"heading": "New wording.", "body": "A clearer explanation."},
        follow_redirects=True,
    )

    _db.session.refresh(principle)
    assert principle.heading == "New wording."
    assert principle.updated_by_id == admin.id

    body = client.get("/").data.decode()
    assert "New wording." in body
    assert "Old wording." not in body


def test_adding_and_deleting_principles_renumbers_the_section(client, admin, login):
    first, second = add_principles("First.", "Second.")
    login(admin)

    client.post("/admin/beliefs/new", data={"heading": "Third.", "body": ""}, follow_redirects=True)
    assert [p.heading for p in Principle.ordered()] == ["First.", "Second.", "Third."]

    client.post(f"/admin/beliefs/{first.id}/delete", data={}, follow_redirects=True)
    remaining = Principle.ordered()
    assert [p.heading for p in remaining] == ["Second.", "Third."]
    # Positions close up rather than leaving a gap.
    assert [p.position for p in remaining] == [0, 1]


def test_moving_a_principle_reorders_the_home_page(client, admin, login):
    first, second = add_principles("First.", "Second.")
    login(admin)

    client.post(
        f"/admin/beliefs/{second.id}/move/up",
        data={"heading": second.heading, "body": second.body},
        follow_redirects=True,
    )
    assert [p.heading for p in Principle.ordered()] == ["Second.", "First."]

    body = client.get("/").data.decode()
    assert body.index("Second.") < body.index("First.")


def test_moving_keeps_edits_made_in_the_same_row(client, admin, login):
    """The move buttons submit the row's form, so its text must not be lost."""
    first, second = add_principles("First.", "Second.")
    login(admin)

    client.post(
        f"/admin/beliefs/{second.id}/move/up",
        data={"heading": "Second, reworded.", "body": "And a new explanation."},
        follow_redirects=True,
    )

    _db.session.refresh(second)
    assert second.heading == "Second, reworded."
    assert second.body == "And a new explanation."
    assert [p.heading for p in Principle.ordered()] == ["Second, reworded.", "First."]


def test_moving_past_the_ends_is_a_no_op(client, admin, login):
    first, second = add_principles("First.", "Second.")
    login(admin)

    client.post(f"/admin/beliefs/{first.id}/move/up", data={"heading": "First.", "body": ""},
                follow_redirects=True)
    assert [p.heading for p in Principle.ordered()] == ["First.", "Second."]


def test_a_principle_cannot_be_saved_empty(client, admin, login):
    principle = add_principles("Says something.")[0]
    login(admin)

    response = client.post(
        f"/admin/beliefs/{principle.id}", data={"heading": "  ", "body": ""}, follow_redirects=True
    )
    assert b"needs a statement" in response.data
    _db.session.refresh(principle)
    assert principle.heading == "Says something."


def test_the_section_heading_is_editable_and_falls_back_to_the_default(client, admin, login):
    add_principles("Something.")
    login(admin)

    client.post("/admin/beliefs/heading", data={"heading": "What we stand for"}, follow_redirects=True)
    assert get_setting("beliefs_heading") == "What we stand for"
    assert b"What we stand for" in client.get("/").data

    # Blanking it is refused, so the section always has a heading.
    client.post("/admin/beliefs/heading", data={"heading": "   "}, follow_redirects=True)
    assert get_setting("beliefs_heading") == "What we stand for"

    _db.session.delete(_db.session.get(SiteSetting, "beliefs_heading"))
    _db.session.commit()
    assert get_setting("beliefs_heading") == "What we hold to be true"
