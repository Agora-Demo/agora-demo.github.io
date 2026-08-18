"""Three-way merge for concurrent article edits.

When two people edit an article from the same starting point, we have all three
inputs a real merge needs: the revision they both loaded (the base), what is in
the database now (theirs), and what was just submitted (mine). Edits to
different parts of the text merge silently; only genuinely overlapping edits
need a person.

Line-based, like every other prose merge — paragraphs are lines, so this is the
right granularity for Markdown.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from difflib import SequenceMatcher

CONFLICT_START = "<<<<<<<"
CONFLICT_SPLIT = "======="
CONFLICT_END = ">>>>>>>"

# One field of the edit form, and how the two sides treated it.
TEXT_FIELDS = ("title", "excerpt")


@dataclass
class MergedText:
    text: str
    conflicts: int = 0

    @property
    def clean(self) -> bool:
        return self.conflicts == 0


def normalize_newlines(text: str) -> str:
    """Browsers submit textareas with CRLF. Store and compare with LF only, so
    the same text typed in two browsers never reads as a change."""
    return (text or "").replace("\r\n", "\n").replace("\r", "\n")


def _changes(base: list[str], other: list[str]) -> list[tuple[int, int, list[str]]]:
    """Every non-equal opcode as (base_start, base_end, replacement lines)."""
    matcher = SequenceMatcher(None, base, other, autojunk=False)
    return [
        (i1, i2, other[j1:j2])
        for tag, i1, i2, j1, j2 in matcher.get_opcodes()
        if tag != "equal"
    ]


def _apply(base: list[str], start: int, end: int, changes) -> list[str]:
    """base[start:end] with `changes` (non-overlapping, ascending) applied."""
    out: list[str] = []
    cursor = start
    for change_start, change_end, replacement in changes:
        out.extend(base[cursor:change_start])
        out.extend(replacement)
        cursor = change_end
    out.extend(base[cursor:end])
    return out


def merge_text(base_text: str, mine_text: str, theirs_text: str,
               mine_label: str = "Your version", theirs_label: str = "Their version") -> MergedText:
    """Merge two edits of `base_text`.

    Non-overlapping edits are combined. Where both sides rewrote the same lines,
    the region is emitted with conflict markers for a person to settle.
    """
    base_text = normalize_newlines(base_text)
    mine_text = normalize_newlines(mine_text)
    theirs_text = normalize_newlines(theirs_text)

    if theirs_text == base_text or theirs_text == mine_text:
        return MergedText(mine_text)
    if mine_text == base_text:
        return MergedText(theirs_text)

    base = base_text.splitlines()
    mine = mine_text.splitlines()
    theirs = theirs_text.splitlines()

    tagged = [("mine", *change) for change in _changes(base, mine)]
    tagged += [("theirs", *change) for change in _changes(base, theirs)]
    # Sorting is stable, so two insertions at the same point keep mine first.
    tagged.sort(key=lambda item: (item[1], item[2]))

    # Group changes whose base ranges genuinely overlap. Ranges that merely
    # touch stay separate: editing consecutive paragraphs is not a conflict.
    clusters: list[dict] = []
    for item in tagged:
        if clusters and item[1] < clusters[-1]["end"]:
            clusters[-1]["end"] = max(clusters[-1]["end"], item[2])
            clusters[-1]["items"].append(item)
        else:
            clusters.append({"start": item[1], "end": item[2], "items": [item]})

    out: list[str] = []
    conflicts = 0
    cursor = 0

    for cluster in clusters:
        start, end = cluster["start"], cluster["end"]
        out.extend(base[cursor:start])

        mine_items = [(s, e, r) for who, s, e, r in cluster["items"] if who == "mine"]
        theirs_items = [(s, e, r) for who, s, e, r in cluster["items"] if who == "theirs"]

        if not theirs_items:
            out.extend(_apply(base, start, end, mine_items))
        elif not mine_items:
            out.extend(_apply(base, start, end, theirs_items))
        else:
            mine_side = _apply(base, start, end, mine_items)
            theirs_side = _apply(base, start, end, theirs_items)
            if mine_side == theirs_side:
                out.extend(mine_side)  # both made the same change
            else:
                conflicts += 1
                out.append(f"{CONFLICT_START} {mine_label}")
                out.extend(mine_side)
                out.append(CONFLICT_SPLIT)
                out.extend(theirs_side)
                out.append(f"{CONFLICT_END} {theirs_label}")

        cursor = end

    out.extend(base[cursor:])

    merged = "\n".join(out)
    if mine_text.endswith("\n") and not merged.endswith("\n"):
        merged += "\n"
    return MergedText(merged, conflicts)


def has_conflict_markers(text: str) -> bool:
    return any(line.startswith(CONFLICT_START) for line in (text or "").splitlines())


@dataclass
class EditMerge:
    """The result of merging one submitted edit against a concurrent save."""

    title: str
    excerpt: str
    body: str
    # Fields where the other person's value was taken because we hadn't touched it.
    took_theirs: list[str] = field(default_factory=list)
    # Fields both sides changed to different values; ours is kept.
    contested: list[str] = field(default_factory=list)
    body_conflicts: int = 0
    theirs: dict = field(default_factory=dict)

    @property
    def clean(self) -> bool:
        """True when the merge needs nobody's attention."""
        return not self.contested and self.body_conflicts == 0

    @property
    def merged_anything(self) -> bool:
        return bool(self.took_theirs) or self.body_conflicts > 0 or "body" in self.took_theirs


def merge_edit(base: dict, theirs: dict, mine: dict,
               mine_label: str = "Your version",
               theirs_label: str = "Their version") -> EditMerge:
    """Field-by-field merge of an article edit.

    A field only conflicts when both sides changed it to different values, so
    someone editing the excerpt never collides with someone editing the body.
    """
    result = EditMerge(
        title=mine.get("title", ""),
        excerpt=mine.get("excerpt", ""),
        body=mine.get("body", ""),
        theirs=dict(theirs),
    )

    for name in TEXT_FIELDS:
        base_value = base.get(name, "")
        their_value = theirs.get(name, "")
        my_value = mine.get(name, "")

        if their_value == base_value or their_value == my_value:
            continue  # they left it alone, or we agree
        if my_value == base_value:
            setattr(result, name, their_value)  # we left it alone; take theirs
            result.took_theirs.append(name)
        else:
            result.contested.append(name)  # both rewrote it; ours is kept

    merged_body = merge_text(
        base.get("body", ""), mine.get("body", ""), theirs.get("body", ""),
        mine_label=mine_label, theirs_label=theirs_label,
    )
    result.body = merged_body.text
    result.body_conflicts = merged_body.conflicts
    if merged_body.text != normalize_newlines(mine.get("body", "")) and merged_body.clean:
        result.took_theirs.append("body")

    return result
