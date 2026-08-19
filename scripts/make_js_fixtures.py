"""Render the round-trip fixtures with the real pipeline.

Run with: npm run fixtures
"""
from __future__ import annotations

import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from app.markdown import render_markdown  # noqa: E402

CASES = {
    "headings": "## The vote, line by line\n\n### What changed in committee",
    "emphasis": "The motion passed **unanimously**, which is *not* what anyone expected.",
    "link": "Read the [full ruling](https://example.org/ruling) before the hearing.",
    "bullets": "- Automatic registration\n- Same-day registration\n- Restored rights",
    "numbered": "1. File the request\n2. Wait 20 days\n3. Publish what comes back",
    "quote": "> Secrecy protects the ballot, never the process.",
    "inline code": "Use `sslmode=require` in the connection string.",
    "image": "![A crowd outside the statehouse](/media/8/rally.jpg)",
    "chart": "```chart\ntype: line\ntitle: Members by year\nx: [2023, 2024]\nseries:\n  - name: Members\n    data: [143000, 198000]\n```",
    "nested list": "- Voting\n  - Registration\n  - Access\n- Transparency",
    "mixed": (
        "## Turnout\n\n"
        "Turnout rose in **every** county we watched.\n\n"
        "```chart\ntype: bar\nx: [A, B]\nseries:\n  - name: Count\n    data: [3, 4]\n```\n\n"
        "![The queue at dawn](/media/2/queue.jpg)\n\n"
        "> It held all day.\n\n"
        "- One\n- Two"
    ),
}


def main() -> None:
    from app import create_app
    from app.config import TestConfig

    app = create_app(TestConfig)
    with app.app_context():
        fixtures = [
            {"name": name, "markdown": markdown, "html": render_markdown(markdown)}
            for name, markdown in CASES.items()
        ]

    out = pathlib.Path(__file__).resolve().parents[1] / "tests" / "js" / "fixtures.json"
    out.write_text(json.dumps(fixtures, indent=2) + "\n")
    print(f"wrote {len(fixtures)} fixtures to {out}")


if __name__ == "__main__":
    main()
