"""The one Markdown pipeline.

parse → chart fences → image figures → sanitize.

The live preview endpoint, the publish step, and the Jekyll importer all call
`render_markdown()`, so what a writer sees in the preview pane is exactly what
readers get. See plans/assembly-flask-rewrite.md §2.
"""

from __future__ import annotations

import re
from html import escape, unescape

import nh3
from markdown_it import MarkdownIt

from .charts import render_chart_fence

# The sanitizer is the security boundary: everything above it may produce HTML,
# nothing below it is trusted. The chart figure is the only exotic shape allowed,
# and its payload is generated server-side from a validated spec.
ALLOWED_TAGS = {
    "p", "br", "hr", "strong", "em", "del", "code", "pre", "blockquote",
    "h2", "h3", "h4", "h5", "h6", "ul", "ol", "li",
    "a", "img", "figure", "figcaption",
    "table", "thead", "tbody", "tfoot", "tr", "th", "td", "caption",
    "div", "span", "sup", "sub",
}

ALLOWED_ATTRIBUTES = {
    # `rel` is owned by the sanitizer's link_rel below, not listed here.
    "a": {"href", "title"},
    "img": {"src", "alt", "title", "width", "height", "loading", "decoding", "srcset", "sizes", "class"},
    "figure": {"class", "data-chart", "data-chart-source"},
    "figcaption": {"class"},
    "div": {"class"},
    "span": {"class"},
    "p": {"class"},
    "pre": {"class"},
    "code": {"class"},
    "table": {"class"},
    "caption": {"class"},
    "th": {"scope", "class"},
    "td": {"class"},
}

URL_SCHEMES = {"http", "https", "mailto"}

# Bios take inline formatting and links only — no images, no charts.
BIO_TAGS = {"p", "br", "strong", "em", "del", "code", "a"}
BIO_ATTRIBUTES = {"a": {"href", "title"}}

_IMG_TAG = re.compile(r"<img\s[^>]*?/?>", re.IGNORECASE)
_ATTR = re.compile(r'(\w[\w-]*)="([^"]*)"')
_STANDALONE_IMG = re.compile(r"<p>\s*(<img\s[^>]*?/?>)\s*</p>", re.IGNORECASE)
_MEDIA_SRC = re.compile(r"^/media/(\d+)/")


def _chart_fence_renderer(self, tokens, idx, options, env):  # noqa: ANN001 - markdown-it signature
    return render_chart_fence(tokens[idx].content)


def _make_parser() -> MarkdownIt:
    md = MarkdownIt("commonmark", {"typographer": True, "linkify": False})
    md.enable(["table", "strikethrough", "replacements", "smartquotes"])

    default_fence = md.renderer.rules.get("fence")

    def fence(tokens, idx, options, env):  # noqa: ANN001 - markdown-it signature
        info = (tokens[idx].info or "").strip().lower()
        if info == "chart":
            return render_chart_fence(tokens[idx].content)
        return default_fence(tokens, idx, options, env)

    md.renderer.rules["fence"] = fence
    return md


_parser = _make_parser()
_bio_parser = MarkdownIt("commonmark", {"typographer": True})


def _media_for_src(src: str):
    """Resolve a local /media/<id>/... URL to its Media row, or None."""
    match = _MEDIA_SRC.match(src or "")
    if not match:
        return None
    try:
        from .extensions import db
        from .models import Media

        return db.session.get(Media, int(match.group(1)))
    except Exception:
        # Rendering must never fail because the database is unreachable.
        return None


def _enhance_img(match: re.Match[str]) -> str:
    tag = match.group(0)
    # These values come out of already-rendered HTML, so they are escaped.
    # Decode them here and escape exactly once on the way back out — otherwise
    # an apostrophe becomes a visible &#x27; and an & in a URL breaks the src.
    attrs = {key: unescape(value) for key, value in _ATTR.findall(tag)}
    src = attrs.get("src", "")

    attrs.setdefault("loading", "lazy")
    attrs.setdefault("decoding", "async")

    media = _media_for_src(src)
    if media is not None and not media.is_vector:
        widths = media.available_widths
        if widths:
            attrs["srcset"] = ", ".join(
                f"{media.url(name)} {width}w" for name, width in widths
            )
            attrs.setdefault("sizes", "(min-width: 1024px) 800px, 100vw")
        if media.width:
            attrs.setdefault("width", str(media.width))
        if media.height:
            attrs.setdefault("height", str(media.height))
        if not attrs.get("alt"):
            attrs["alt"] = media.alt_text or ""

    rendered = " ".join(f'{key}="{escape(value, quote=True)}"' for key, value in attrs.items())
    return f"<img {rendered}>"


def _wrap_standalone_img(match: re.Match[str]) -> str:
    tag = match.group(1)
    # Same again: the alt attribute is escaped, and the caption is text.
    alt = unescape(dict(_ATTR.findall(tag)).get("alt", "")).strip()
    caption = f"<figcaption>{escape(alt, quote=False)}</figcaption>" if alt else ""
    return f'<figure class="figure">{tag}{caption}</figure>'


def _enhance_images(html: str) -> str:
    """Responsive sources for our own uploads, and figures with captions from alt text."""
    html = _IMG_TAG.sub(_enhance_img, html)
    return _STANDALONE_IMG.sub(_wrap_standalone_img, html)


def render_markdown(text: str) -> str:
    """Article bodies: full block Markdown, chart fences, image figures."""
    if not (text or "").strip():
        return ""
    html = _parser.render(text)
    html = _enhance_images(html)
    return nh3.clean(
        html,
        tags=ALLOWED_TAGS,
        attributes=ALLOWED_ATTRIBUTES,
        url_schemes=URL_SCHEMES,
        link_rel="nofollow noopener noreferrer",
    )


def render_bio(text: str) -> str:
    """Member backgrounds: inline formatting and links only."""
    if not (text or "").strip():
        return ""
    html = _bio_parser.render(text)
    return nh3.clean(
        html,
        tags=BIO_TAGS,
        attributes=BIO_ATTRIBUTES,
        url_schemes={"https", "mailto"},
        link_rel="nofollow noopener noreferrer",
    )


def strip_html(html: str) -> str:
    """Plain text, for meta descriptions and feed summaries."""
    return re.sub(r"\s+", " ", nh3.clean(html or "", tags=set())).strip()
