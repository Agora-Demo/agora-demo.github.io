"""The render pipeline: charts from datapoints, and the sanitizer boundary."""

from __future__ import annotations

import json
import re
from html.parser import HTMLParser

import pytest

from app.charts import ChartSpecError, parse_chart_spec
from app.markdown import render_bio, render_markdown

CHART = """```chart
type: line
title: Members by year
x: [2022, 2023, 2024]
series:
  - name: Members
    data: [96000, 143000, 198000]
```"""


def test_chart_fence_becomes_a_figure_with_the_validated_payload():
    html = render_markdown(CHART)
    assert 'class="chart"' in html

    payload = json.loads(re.search(r'data-chart="([^"]+)"', html).group(1).replace("&quot;", '"'))
    assert payload["type"] == "line"
    assert payload["labels"] == ["2022", "2023", "2024"]
    assert payload["series"][0]["data"] == [96000, 143000, 198000]


def test_chart_always_ships_its_numbers_as_a_table():
    """Feeds, crawlers, and screen readers must get the data without JavaScript."""
    html = render_markdown(CHART)
    assert "chart-fallback" in html
    assert "96000" in html
    assert "<th scope=\"row\">Members</th>" in html


def test_invalid_chart_renders_a_friendly_note_not_a_broken_page():
    html = render_markdown("```chart\ntype: pie\ndata: [1, 2]\n```")
    assert "chart-error" in html
    assert "Unknown chart type" in html
    assert "line, bar, area, scatter, donut" in html


@pytest.mark.parametrize(
    "source, message",
    [
        ("type: line\nx: [1, 2]\nseries:\n  - name: A\n    data: [1, 2, 3]", "must match"),
        ("type: donut\nseries:\n  - name: A\n    data: [1]", "needs an `x:` list"),
        ("type: line\nseries: []", "at least one entry"),
        ("type: line\nseries:\n  - name: A\n    data: [1, 'x']", "must be a number"),
        ("[1, 2, 3]", "list of settings"),
    ],
)
def test_chart_validation_messages_are_written_for_the_editor(source, message):
    with pytest.raises(ChartSpecError) as excinfo:
        parse_chart_spec(source)
    assert message in str(excinfo.value)


def test_scatter_and_donut_are_supported():
    scatter = parse_chart_spec("type: scatter\nseries:\n  - name: A\n    data: [[1, 2], {x: 3, y: 4}]")
    assert scatter["series"][0]["data"] == [{"x": 1.0, "y": 2.0}, {"x": 3.0, "y": 4.0}]

    donut = parse_chart_spec("type: donut\nx: [A, B]\nseries:\n  - name: Split\n    data: [30, 70]")
    assert donut["type"] == "donut"


def test_sanitizer_strips_scripts_and_javascript_urls():
    html = render_markdown(
        "<script>alert(1)</script>\n\n"
        '<img src=x onerror="alert(1)">\n\n'
        "[click](javascript:alert(1))\n\n"
        '<a href="javascript:alert(2)">raw</a>\n\n'
        '<a href="https://ok.example">fine</a>'
    )
    assert "<script" not in html
    assert "onerror" not in html
    # No dangerous scheme survives as an attribute. (Markdown's own
    # `[click](javascript:…)` never becomes a link at all — it stays escaped
    # text — so the property to assert is about hrefs, not the substring.)
    assert "javascript:" not in re.sub(r">[^<]*<", "><", html)
    assert "https://ok.example" in html


def test_outbound_links_get_rel_attributes():
    html = render_markdown("[out](https://example.org)")
    assert 'rel="nofollow noopener noreferrer"' in html


def test_standalone_image_becomes_a_figure_with_its_alt_as_caption():
    html = render_markdown("![A crowd at the statehouse](/media/1/photo.jpg)")
    assert '<figure class="figure">' in html
    assert "<figcaption>A crowd at the statehouse</figcaption>" in html
    assert 'loading="lazy"' in html


def test_bios_take_inline_formatting_but_never_images_or_charts():
    html = render_bio("Hi **there** ![no](x.png)\n\n```chart\ntype: line\n```")
    assert "<strong>there</strong>" in html
    assert "<img" not in html
    assert "chart" not in html


def test_bio_links_must_be_https_or_mailto():
    assert "http://insecure.example" not in render_bio("[x](http://insecure.example)")
    assert "https://secure.example" in render_bio("[x](https://secure.example)")


# --------------------------------------------------- escaping image figures
#
# The bug: attribute values were read back out of already-rendered HTML and
# escaped a second time, so an apostrophe in the alt text surfaced to readers as
# a literal &#x27; and an & in a URL became &amp;amp;, breaking the src.


def test_an_apostrophe_in_alt_text_reads_normally():
    html = render_markdown(
        "![Europe's Guide to Surviving Another Trump Presidency](/media/8/post-landscape-6.jpg?v=content)"
    )
    assert "<figcaption>Europe's Guide to Surviving Another Trump Presidency</figcaption>" in html
    assert 'alt="Europe\'s Guide to Surviving Another Trump Presidency"' in html
    assert "&#x27;" not in html
    assert "&amp;#" not in html


def test_an_ampersand_survives_in_the_url_and_the_caption():
    html = render_markdown("![Two words & more](/media/8/a.jpg?v=content&w=800)")
    # Escaped exactly once: the browser reads back the single & it was given.
    assert 'src="/media/8/a.jpg?v=content&amp;w=800"' in html
    assert "&amp;amp;" not in html
    assert "<figcaption>Two words &amp; more</figcaption>" in html


def test_quotes_in_alt_text_stay_inside_the_attribute():
    html = render_markdown('![A "quoted" phrase](/media/8/b.jpg)')
    assert 'alt="A &quot;quoted&quot; phrase"' in html
    assert "<figcaption>A \"quoted\" phrase</figcaption>" in html


@pytest.mark.parametrize(
    "alt",
    [
        '"><script>alert(1)</script>',
        "\" onerror=\"alert(1)",
        "<img src=x onerror=alert(1)>",
        "&quot;&gt;&lt;script&gt;alert(1)&lt;/script&gt;",
    ],
)
def test_decoding_alt_text_cannot_break_out_of_the_tag(alt):
    """Values are decoded before being re-escaped — that must not open a hole.

    The property is structural: whatever the text says, it stays *inside* the
    quoted value and never becomes an attribute of its own. ("onerror=" may
    legitimately appear as data within alt, which is why this checks the parsed
    attribute names rather than the raw string.)
    """
    html = render_markdown(f"![{alt}](/media/8/c.jpg)")
    assert "<script" not in html
    assert html.count("<img") == 1

    tag = re.search(r"<img\s[^>]*>", html).group(0)
    names = {name.lower() for name, _ in re.findall(r'(\w[\w-]*)="([^"]*)"', tag)}
    assert not any(name.startswith("on") for name in names), names
    assert names <= {"src", "alt", "title", "loading", "decoding", "srcset", "sizes", "width", "height", "class"}


def test_a_chart_keeps_its_source_for_the_round_trip():
    """The formatted editor puts this back verbatim rather than reformatting data."""
    source = "type: line\ntitle: Members by year\nx: [2023, 2024]\nseries:\n  - name: Members\n    data: [143000, 198000]"
    html = render_markdown(f"```chart\n{source}\n```")

    assert "data-chart-source=" in html
    stored = re.search(r'data-chart-source="([^"]*)"', html).group(1)
    from html import unescape

    assert unescape(stored) == source


def test_the_chart_source_survives_the_sanitiser_without_becoming_markup():
    """Markup written inside chart data must stay data.

    Checked by parsing rather than by string search: `<` inside a quoted
    attribute value is ordinary text, so the raw HTML legitimately *contains*
    "<script" while no script element exists. What matters is what a parser
    builds.
    """
    html = render_markdown(
        '```chart\ntype: line\ntitle: "</figure><script>x</script>"\n'
        "x: [1]\nseries:\n  - name: A\n    data: [2]\n```"
    )

    class Tags(HTMLParser):
        def __init__(self):
            super().__init__()
            self.tags: list[str] = []

        def handle_starttag(self, tag, attrs):
            self.tags.append(tag)

    parser = Tags()
    parser.feed(html)

    assert parser.tags.count("script") == 0
    assert parser.tags.count("figure") == 1
