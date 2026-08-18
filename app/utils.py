"""Small shared helpers."""

from __future__ import annotations

import re
import unicodedata
from datetime import datetime, timezone

_SLUG_STRIP = re.compile(r"[^\w\s-]", re.UNICODE)
_SLUG_SPACE = re.compile(r"[-\s]+")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def slugify(value: str, max_length: int = 80) -> str:
    """URL-safe slug. Keeps ASCII letters, digits, and hyphens."""
    value = unicodedata.normalize("NFKD", str(value))
    value = value.encode("ascii", "ignore").decode("ascii")
    value = _SLUG_STRIP.sub("", value).strip().lower()
    value = _SLUG_SPACE.sub("-", value)
    return value[:max_length].strip("-") or "untitled"


def unique_slug(base: str, exists) -> str:
    """Append -2, -3, ... until `exists(slug)` is False."""
    slug = slugify(base)
    if not exists(slug):
        return slug
    n = 2
    while exists(f"{slug}-{n}"):
        n += 1
    return f"{slug}-{n}"


def excerpt_from_markdown(markdown_text: str, length: int = 200) -> str:
    """First meaningful paragraph, stripped of Markdown syntax, for meta descriptions."""
    text = re.sub(r"```.*?```", "", markdown_text or "", flags=re.DOTALL)
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith(("#", ">", "-", "*", "|", "!")):
            continue
        line = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", line)
        line = re.sub(r"[*_`]", "", line)
        line = line.strip()
        if line:
            return line[:length].rstrip() + ("…" if len(line) > length else "")
    return ""


def monogram(name: str) -> str:
    """Single display letter for members without a photo."""
    for char in (name or "").strip():
        if char.isalnum():
            return char.upper()
    return "A"
