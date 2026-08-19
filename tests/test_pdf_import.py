"""Turning a PDF into a draft. The model is always faked — no network here."""

from __future__ import annotations

import io

import pytest
from sqlalchemy import select

from app.extensions import db as _db
from app.models import IMPORT_DONE, IMPORT_FAILED, PdfImport
from app.pdf_import import (
    PdfImportError,
    PdfPage,
    combine,
    count_pages,
    extract_pages,
    looks_like_pdf,
    transcribe_page,
)


def simple_pdf(lines: list[str]) -> bytes:
    """Build a minimal valid PDF by hand — no extra dependency needed."""
    objects = []
    page_ids = []
    contents = []

    for index, line in enumerate(lines):
        stream = f"BT /F1 24 Tf 72 720 Td ({line}) Tj ET".encode("latin-1")
        contents.append(stream)

    # 1 catalog, 2 pages, then per page: page object + content stream, then font.
    n_pages = len(lines)
    font_id = 3 + n_pages * 2
    for index in range(n_pages):
        page_id = 3 + index * 2
        content_id = page_id + 1
        page_ids.append(page_id)
        objects.append(
            (page_id, f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
                      f"/Resources << /Font << /F1 {font_id} 0 R >> >> "
                      f"/Contents {content_id} 0 R >>".encode("latin-1"))
        )
        objects.append(
            (content_id, b"<< /Length " + str(len(contents[index])).encode() + b" >>\nstream\n"
             + contents[index] + b"\nendstream")
        )

    kids = " ".join(f"{pid} 0 R" for pid in page_ids)
    header = [
        (1, b"<< /Type /Catalog /Pages 2 0 R >>"),
        (2, f"<< /Type /Pages /Kids [{kids}] /Count {n_pages} >>".encode("latin-1")),
    ]
    objects = header + objects + [
        (font_id, b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    ]

    out = bytearray(b"%PDF-1.4\n")
    offsets = {}
    for number, body in sorted(objects):
        offsets[number] = len(out)
        out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"

    xref_at = len(out)
    count = max(offsets) + 1
    out += f"xref\n0 {count}\n".encode()
    out += b"0000000000 65535 f \n"
    for number in range(1, count):
        out += f"{offsets.get(number, 0):010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {count} /Root 1 0 R >>\nstartxref\n{xref_at}\n%%EOF\n".encode()
    return bytes(out)


@pytest.fixture
def pdf_two_pages():
    return simple_pdf(["Page one says this.", "Page two says that."])


# ------------------------------------------------------------------ reading


def test_a_pdf_is_recognised_by_its_contents(pdf_two_pages):
    assert looks_like_pdf(pdf_two_pages)
    assert not looks_like_pdf(b"MZ this is an executable")
    assert not looks_like_pdf(b"")


def test_pages_are_counted_and_read(pdf_two_pages):
    assert count_pages(pdf_two_pages) == 2

    pages = extract_pages(pdf_two_pages, max_pages=10, with_images=False)
    assert [page.number for page in pages] == [1, 2]
    assert "Page one" in pages[0].text
    assert "Page two" in pages[1].text


def test_reading_stops_at_the_page_limit(pdf_two_pages):
    assert len(extract_pages(pdf_two_pages, max_pages=1, with_images=False)) == 1


def test_a_file_that_is_not_a_pdf_is_refused():
    with pytest.raises(PdfImportError):
        count_pages(b"not a pdf at all")


def test_pages_render_to_images_for_vision_models(pdf_two_pages):
    pages = extract_pages(pdf_two_pages, max_pages=2, with_images=True)
    assert pages[0].image_png is not None
    assert pages[0].image_png[:8] == b"\x89PNG\r\n\x1a\n"


def test_transcriptions_are_joined_with_blank_lines():
    assert combine(["# One", "", "  # Two  "]) == "# One\n\n# Two\n"


# ------------------------------------------------------- talking to a model


def test_a_page_is_sent_with_its_image_and_text(monkeypatch):
    captured = {}

    def fake_completion(**kwargs):
        captured.update(kwargs)
        return type("R", (), {"choices": [type("C", (), {"message": type("M", (), {"content": "## Read back"})()})()]})()

    import litellm

    monkeypatch.setattr(litellm, "completion", fake_completion)

    page = PdfPage(number=2, text="The text layer.", image_png=b"\x89PNG\r\n\x1a\nfake")
    out = transcribe_page(page, 5, {"model": "gpt-4o-mini", "vision": True})

    assert out == "## Read back"
    assert captured["model"] == "gpt-4o-mini"
    assert captured["temperature"] == 0
    content = captured["messages"][1]["content"]
    assert any(part.get("type") == "image_url" for part in content)
    assert any("The text layer." in part.get("text", "") for part in content)
    assert "page 2 of 5" in content[0]["text"]
    # The instruction that matters most: reproduce, do not summarise.
    assert "Never summarise" in captured["messages"][0]["content"]


def test_a_model_without_vision_falls_back_to_the_text_layer(monkeypatch):
    calls = []

    def fake_completion(**kwargs):
        calls.append(kwargs)
        content = kwargs["messages"][1]["content"]
        if isinstance(content, list):
            raise RuntimeError("This model does not support image input")
        return type("R", (), {"choices": [type("C", (), {"message": type("M", (), {"content": "from text"})()})()]})()

    import litellm

    monkeypatch.setattr(litellm, "completion", fake_completion)

    page = PdfPage(number=1, text="Readable text.", image_png=b"fake-image")
    assert transcribe_page(page, 1, {"model": "some-text-model", "vision": True}) == "from text"
    assert len(calls) == 2  # tried the image, then the text


def test_provider_errors_are_reported_in_plain_language(monkeypatch):
    import litellm

    monkeypatch.setattr(litellm, "completion", lambda **k: (_ for _ in ()).throw(RuntimeError("Invalid API key provided")))

    page = PdfPage(number=1, text="", image_png=None)
    with pytest.raises(PdfImportError) as excinfo:
        transcribe_page(page, 1, {"model": "gpt-4o-mini", "vision": False})
    assert "API key" in str(excinfo.value)


# ------------------------------------------------------------ the whole job


@pytest.fixture
def configured(app):
    app.config["LITELLM_MODEL"] = "test-model"
    app.config["PDF_IMPORT_VISION"] = False
    return app


def test_the_feature_is_off_until_a_model_is_configured(client, editor, login, app, pdf_two_pages):
    app.config["LITELLM_MODEL"] = ""
    login(editor)
    response = client.post(
        "/admin/api/pdf-import",
        data={"file": (io.BytesIO(pdf_two_pages), "report.pdf")},
        content_type="multipart/form-data",
    )
    assert response.status_code == 503
    assert "not configured" in response.get_json()["error"]


def test_the_editor_says_so_when_it_is_not_configured(client, editor, login, app):
    app.config["LITELLM_MODEL"] = ""
    login(editor)
    page = client.get("/admin/articles/new").data.decode()
    assert "Start from a PDF" in page
    assert "LITELLM_MODEL" in page


def test_the_editor_offers_the_upload_when_configured(client, editor, login, configured):
    login(editor)
    page = client.get("/admin/articles/new").data.decode()
    assert 'id="pdf-input"' in page
    assert "test-model" in page


def test_a_pdf_is_read_page_by_page_into_markdown(client, editor, login, configured, pdf_two_pages, monkeypatch):
    seen = []

    def fake_completion(**kwargs):
        seen.append(kwargs)
        body = f"## Page {len(seen)}"
        return type("R", (), {"choices": [type("C", (), {"message": type("M", (), {"content": body})()})()]})()

    import litellm

    monkeypatch.setattr(litellm, "completion", fake_completion)

    login(editor)
    response = client.post(
        "/admin/api/pdf-import",
        data={"file": (io.BytesIO(pdf_two_pages), "report.pdf")},
        content_type="multipart/form-data",
    )
    assert response.status_code == 200
    job_id = response.get_json()["id"]

    _wait_for(job_id)
    job = _db.session.get(PdfImport, job_id)
    assert job.status == IMPORT_DONE
    assert job.completed_pages == 2
    assert job.markdown == "## Page 1\n\n## Page 2\n"
    assert len(seen) == 2  # one call per page

    payload = client.get(f"/admin/api/pdf-import/{job_id}").get_json()
    assert payload["status"] == "done"
    assert payload["markdown"] == job.markdown


def test_a_failing_model_leaves_a_readable_error(client, editor, login, configured, pdf_two_pages, monkeypatch):
    import litellm

    monkeypatch.setattr(litellm, "completion",
                        lambda **k: (_ for _ in ()).throw(RuntimeError("rate limit exceeded")))

    login(editor)
    job_id = client.post(
        "/admin/api/pdf-import",
        data={"file": (io.BytesIO(pdf_two_pages), "report.pdf")},
        content_type="multipart/form-data",
    ).get_json()["id"]

    _wait_for(job_id)
    job = _db.session.get(PdfImport, job_id)
    assert job.status == IMPORT_FAILED
    assert "rate limiting" in job.error


def test_non_pdf_uploads_are_refused(client, editor, login, configured):
    login(editor)
    response = client.post(
        "/admin/api/pdf-import",
        data={"file": (io.BytesIO(b"just some text"), "notes.pdf")},
        content_type="multipart/form-data",
    )
    assert response.status_code == 400
    assert "not a PDF" in response.get_json()["error"]


def test_the_page_limit_is_reported_back(client, editor, login, configured, monkeypatch):
    configured.config["PDF_IMPORT_MAX_PAGES"] = 1
    import litellm

    monkeypatch.setattr(litellm, "completion",
                        lambda **k: type("R", (), {"choices": [type("C", (), {"message": type("M", (), {"content": "x"})()})()]})())

    login(editor)
    payload = client.post(
        "/admin/api/pdf-import",
        data={"file": (io.BytesIO(simple_pdf(["a", "b", "c"])), "long.pdf")},
        content_type="multipart/form-data",
    ).get_json()

    assert payload["pages_in_file"] == 3
    assert payload["total_pages"] == 1
    assert payload["truncated"] is True


def test_one_person_cannot_watch_another_persons_import(client, editor, admin, login, configured, pdf_two_pages, monkeypatch):
    import litellm

    monkeypatch.setattr(litellm, "completion",
                        lambda **k: type("R", (), {"choices": [type("C", (), {"message": type("M", (), {"content": "x"})()})()]})())

    login(editor)
    job_id = client.post(
        "/admin/api/pdf-import",
        data={"file": (io.BytesIO(pdf_two_pages), "report.pdf")},
        content_type="multipart/form-data",
    ).get_json()["id"]
    client.post("/admin/logout")

    login(admin)
    assert client.get(f"/admin/api/pdf-import/{job_id}").status_code == 404


def _wait_for(job_id: int, seconds: float = 10.0) -> None:
    """Wait for the worker thread to finish the job."""
    import time

    deadline = time.time() + seconds
    while time.time() < deadline:
        _db.session.expire_all()
        job = _db.session.get(PdfImport, job_id)
        if job is not None and job.status in (IMPORT_DONE, IMPORT_FAILED):
            return
        time.sleep(0.05)
    raise AssertionError("the import never finished")
