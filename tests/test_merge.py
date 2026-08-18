"""The three-way merge, on its own."""

from __future__ import annotations

from app.merge import has_conflict_markers, merge_edit, merge_text

BASE = """The assembly met on Tuesday.

Turnout was higher than last year.

The vote passed on the second reading."""


def test_edits_to_different_paragraphs_merge_silently():
    mine = BASE.replace("The assembly met on Tuesday.", "The assembly met on Tuesday evening.")
    theirs = BASE.replace("The vote passed on the second reading.", "The vote passed unanimously.")

    result = merge_text(BASE, mine, theirs)

    assert result.clean
    assert "Tuesday evening" in result.text
    assert "passed unanimously" in result.text
    assert "second reading" not in result.text


def test_both_rewriting_the_same_line_is_a_conflict_with_both_versions_kept():
    mine = BASE.replace("Turnout was higher than last year.", "Turnout beat last year by a mile.")
    theirs = BASE.replace("Turnout was higher than last year.", "Turnout rose sharply.")

    result = merge_text(BASE, mine, theirs, mine_label="Yours", theirs_label="Wren's")

    assert not result.clean
    assert result.conflicts == 1
    assert "Turnout beat last year by a mile." in result.text
    assert "Turnout rose sharply." in result.text
    assert "<<<<<<< Yours" in result.text
    assert ">>>>>>> Wren's" in result.text
    # Untouched paragraphs stay out of the conflict.
    assert result.text.count("<<<<<<<") == 1


def test_the_same_edit_made_twice_is_not_a_conflict():
    edited = BASE.replace("Turnout was higher", "Turnout was much higher")
    result = merge_text(BASE, edited, edited)
    assert result.clean
    assert result.text == edited


def test_an_untouched_side_yields_the_other():
    changed = BASE + "\n\nA closing line."
    assert merge_text(BASE, BASE, changed).text == changed
    assert merge_text(BASE, changed, BASE).text == changed


def test_additions_at_different_points_both_survive():
    mine = "Opening.\n\n" + BASE
    theirs = BASE + "\n\nClosing."

    result = merge_text(BASE, mine, theirs)

    assert result.clean
    assert result.text.startswith("Opening.")
    assert result.text.endswith("Closing.")


def test_a_deletion_by_one_side_is_kept():
    theirs = BASE.replace("\n\nTurnout was higher than last year.", "")
    mine = BASE.replace("The assembly met on Tuesday.", "The assembly convened on Tuesday.")

    result = merge_text(BASE, mine, theirs)

    assert result.clean
    assert "Turnout" not in result.text
    assert "convened" in result.text


def test_deleting_a_line_the_other_rewrote_is_a_conflict():
    mine = BASE.replace("Turnout was higher than last year.", "Turnout doubled.")
    theirs = BASE.replace("\n\nTurnout was higher than last year.", "")

    result = merge_text(BASE, mine, theirs)

    assert not result.clean
    assert has_conflict_markers(result.text)


def test_merging_into_an_empty_base():
    result = merge_text("", "Mine.", "")
    assert result.clean and result.text == "Mine."


def test_trailing_newline_is_preserved():
    base, mine, theirs = "a\nb\n", "a\nB\n", "A\nb\n"
    assert merge_text(base, mine, theirs).text.endswith("\n")


# --------------------------------------------------------------- whole edits


def fields(title="T", excerpt="E", body=BASE):
    return {"title": title, "excerpt": excerpt, "body": body}


def test_editing_different_fields_never_conflicts():
    """Someone fixing the excerpt must not block someone rewriting the body."""
    base = fields()
    theirs = fields(excerpt="A sharper summary.")
    mine = fields(body=BASE + "\n\nAnd a new paragraph.")

    result = merge_edit(base, theirs, mine)

    assert result.clean
    assert result.excerpt == "A sharper summary."  # theirs, since we left it alone
    assert "And a new paragraph." in result.body   # ours
    assert result.took_theirs == ["excerpt"]


def test_both_retitling_is_contested_and_ours_is_kept():
    base = fields()
    theirs = fields(title="Their headline")
    mine = fields(title="My headline")

    result = merge_edit(base, theirs, mine)

    assert not result.clean
    assert result.contested == ["title"]
    assert result.title == "My headline"
    assert result.theirs["title"] == "Their headline"


def test_a_body_conflict_marks_the_edit_as_needing_attention():
    base = fields()
    theirs = fields(body=BASE.replace("Turnout was higher than last year.", "Turnout rose."))
    mine = fields(body=BASE.replace("Turnout was higher than last year.", "Turnout climbed."))

    result = merge_edit(base, theirs, mine)

    assert not result.clean
    assert result.body_conflicts == 1
    assert not result.contested
    assert has_conflict_markers(result.body)


def test_identical_submissions_are_a_no_op():
    base = fields()
    same = fields(title="Same", body=BASE + "\n\nSame ending.")

    result = merge_edit(base, same, same)

    assert result.clean
    assert result.title == "Same"
    assert result.body == same["body"]


def test_browser_line_endings_do_not_read_as_changes():
    """Textareas submit CRLF; the same prose typed twice must not conflict."""
    unix = "One line.\n\nTwo line."
    windows = "One line.\r\n\r\nTwo line."

    assert merge_text(unix, windows, unix).clean
    assert merge_text(unix, windows, windows).text == unix

    # A real edit alongside a line-ending difference still merges cleanly.
    theirs = "One line.\r\n\r\nTwo line.\r\n\r\nThree."
    result = merge_text(unix, windows, theirs)
    assert result.clean
    assert "Three." in result.text
    assert "\r" not in result.text
