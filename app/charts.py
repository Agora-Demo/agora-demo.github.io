"""``` chart ``` fences: datapoints in, interactive figure out.

Writers supply only data. This module parses the YAML (JSON is valid YAML too),
validates it against a schema, and emits a `<figure data-chart="...">` whose
payload is generated here — writer input never becomes raw HTML, so the
sanitizer downstream can stay strict. An invalid spec renders a friendly inline
error instead of a broken page. See plans/assembly-flask-rewrite.md §5.
"""

from __future__ import annotations

import json
from html import escape
from typing import Any

import yaml

CHART_TYPES = ("line", "bar", "area", "scatter", "donut")
MAX_SERIES = 12
MAX_POINTS = 500


class ChartSpecError(ValueError):
    """Raised with a message written for the person editing the article."""


def _as_number(value: Any, where: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ChartSpecError(f"{where} must be a number, got {value!r}.")
    return float(value)


def _parse_point(value: Any, index: int, series_name: str) -> dict[str, float]:
    """Scatter points: [x, y] or {x: .., y: ..}."""
    where = f"Point {index + 1} of series “{series_name}”"
    if isinstance(value, dict):
        if "x" not in value or "y" not in value:
            raise ChartSpecError(f"{where} needs both an x and a y value.")
        return {"x": _as_number(value["x"], f"{where} x"), "y": _as_number(value["y"], f"{where} y")}
    if isinstance(value, (list, tuple)):
        if len(value) != 2:
            raise ChartSpecError(f"{where} must be a pair like [12, 40].")
        return {"x": _as_number(value[0], f"{where} x"), "y": _as_number(value[1], f"{where} y")}
    raise ChartSpecError(f"{where} must be [x, y] or {{x: .., y: ..}}.")


def parse_chart_spec(source: str) -> dict[str, Any]:
    """Validate a fence body and return the payload handed to Chart.js.

    Raises ChartSpecError with an editor-facing message.
    """
    if not source.strip():
        raise ChartSpecError("The chart block is empty. Add a type and at least one series.")

    try:
        raw = yaml.safe_load(source)
    except yaml.YAMLError as exc:
        detail = str(getattr(exc, "problem", exc) or exc).strip()
        raise ChartSpecError(f"Could not read the chart data: {detail}.") from exc

    if not isinstance(raw, dict):
        raise ChartSpecError("A chart block must be a list of settings, like `type: line`.")

    chart_type = str(raw.get("type", "line")).strip().lower()
    if chart_type not in CHART_TYPES:
        raise ChartSpecError(
            f"Unknown chart type “{chart_type}”. Use one of: {', '.join(CHART_TYPES)}."
        )

    # `series` is the general form; a bare `data:` list is the one-series shorthand.
    raw_series = raw.get("series")
    if raw_series is None and "data" in raw:
        raw_series = [{"name": raw.get("name", ""), "data": raw["data"]}]
    if not isinstance(raw_series, list) or not raw_series:
        raise ChartSpecError("Add at least one entry under `series:` with a `data:` list.")
    if len(raw_series) > MAX_SERIES:
        raise ChartSpecError(f"That is {len(raw_series)} series; {MAX_SERIES} is the maximum.")

    labels = raw.get("x") or raw.get("labels") or []
    if labels and not isinstance(labels, list):
        raise ChartSpecError("`x:` must be a list, like [2022, 2023, 2024].")
    labels = [str(label) for label in labels]

    series: list[dict[str, Any]] = []
    for index, entry in enumerate(raw_series):
        if not isinstance(entry, dict):
            raise ChartSpecError(f"Series {index + 1} must have a `name:` and a `data:` list.")
        name = str(entry.get("name") or f"Series {index + 1}")
        data = entry.get("data")
        if not isinstance(data, list) or not data:
            raise ChartSpecError(f"Series “{name}” needs a `data:` list with at least one value.")
        if len(data) > MAX_POINTS:
            raise ChartSpecError(
                f"Series “{name}” has {len(data)} points; {MAX_POINTS} is the maximum."
            )
        if chart_type == "scatter":
            points = [_parse_point(value, i, name) for i, value in enumerate(data)]
            series.append({"name": name, "data": points})
        else:
            values = [_as_number(value, f"Value {i + 1} of series “{name}”") for i, value in enumerate(data)]
            if labels and len(values) != len(labels):
                raise ChartSpecError(
                    f"Series “{name}” has {len(values)} values but `x:` lists {len(labels)} labels. "
                    "They must match."
                )
            series.append({"name": name, "data": values})

    if chart_type == "donut":
        if len(series) != 1:
            raise ChartSpecError("A donut chart takes exactly one series.")
        if not labels:
            raise ChartSpecError("A donut chart needs an `x:` list naming each slice.")
    if chart_type in ("line", "bar", "area") and not labels:
        labels = [str(i + 1) for i in range(len(series[0]["data"]))]

    return {
        "type": chart_type,
        "title": str(raw.get("title") or "").strip(),
        "labels": labels,
        "series": series,
        "xLabel": str(raw.get("x_label") or raw.get("xLabel") or "").strip(),
        "yLabel": str(raw.get("y_label") or raw.get("yLabel") or "").strip(),
        "stacked": bool(raw.get("stacked", False)),
    }


def _fallback_table(spec: dict[str, Any]) -> str:
    """The same datapoints as a table.

    Visible when JavaScript never runs, and kept in the accessibility tree
    afterwards, so feeds, crawlers, and screen readers all get real numbers.
    """
    rows: list[str] = []
    if spec["type"] == "scatter":
        head = "<tr><th scope='col'>Series</th><th scope='col'>X</th><th scope='col'>Y</th></tr>"
        for entry in spec["series"]:
            for point in entry["data"]:
                rows.append(
                    f"<tr><th scope='row'>{escape(entry['name'])}</th>"
                    f"<td>{point['x']:g}</td><td>{point['y']:g}</td></tr>"
                )
    else:
        headers = "".join(f"<th scope='col'>{escape(label)}</th>" for label in spec["labels"])
        head = f"<tr><th scope='col'>Series</th>{headers}</tr>"
        for entry in spec["series"]:
            cells = "".join(f"<td>{value:g}</td>" for value in entry["data"])
            rows.append(f"<tr><th scope='row'>{escape(entry['name'])}</th>{cells}</tr>")

    caption = f"<caption>{escape(spec['title'])}</caption>" if spec["title"] else ""
    return (
        "<table class='chart-fallback'>"
        f"{caption}<thead>{head}</thead><tbody>{''.join(rows)}</tbody></table>"
    )


def chart_figure_html(spec: dict[str, Any], source: str = "") -> str:
    """Figure carrying the validated payload, plus the data table fallback.

    `source` is the fence body exactly as it was written. The rich editor treats
    a chart as one uneditable block and puts this back verbatim when it converts
    the document to Markdown, so a round trip never reformats someone's data.
    """
    payload = escape(json.dumps(spec, separators=(",", ":"), ensure_ascii=False), quote=True)
    title = f"<figcaption class='chart-title'>{escape(spec['title'])}</figcaption>" if spec["title"] else ""
    original = f' data-chart-source="{escape(source.strip(), quote=True)}"' if source.strip() else ""
    return (
        f"<figure class='chart' data-chart=\"{payload}\"{original}>"
        f"{title}<div class='chart-canvas'></div>{_fallback_table(spec)}"
        "</figure>"
    )


def chart_error_html(message: str, source: str) -> str:
    """Inline, friendly error — shown in the preview pane instead of a broken page."""
    return (
        "<div class='chart-error' role='note'>"
        "<p class='chart-error-title'>This chart could not be drawn</p>"
        f"<p class='chart-error-message'>{escape(message)}</p>"
        f"<pre class='chart-error-source'><code>{escape(source.strip())}</code></pre>"
        "</div>"
    )


def render_chart_fence(source: str) -> str:
    try:
        return chart_figure_html(parse_chart_spec(source), source=source)
    except ChartSpecError as exc:
        return chart_error_html(str(exc), source)
