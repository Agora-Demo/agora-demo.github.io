"""Turn an uploaded PDF into Markdown, one page at a time.

Each page is handed to a model through LiteLLM — configured entirely from the
environment, so any provider LiteLLM supports works without code changes — and
asked to reproduce that page's content as Markdown rather than summarise it.

Pages are sent as images by default, because layout, tables, and scans survive
that far better than extracted text. The extracted text goes along with the
image as a transcription hint, and stands in on its own when a page cannot be
rendered or the model has no vision.

The result lands in the editor as ordinary Markdown, which means it goes
through the same sanitiser as anything a person types. See
plans/assembly-flask-rewrite.md §5 for that pipeline.
"""

from __future__ import annotations

import base64
import io
import logging
import re
from dataclasses import dataclass

logger = logging.getLogger(__name__)

PDF_MAGIC = b"%PDF-"

# Wide enough for small print to survive, small enough to keep tokens sane.
RENDER_SCALE = 2.0
MAX_IMAGE_EDGE = 2000

SYSTEM_PROMPT = """\
You transcribe pages of documents into Markdown for an editorial CMS.

Reproduce the page's content exactly:
- Keep every sentence, figure, and label as written. Never summarise, shorten,
  reword, translate, or comment.
- Never invent content. If something is illegible, write [illegible] in its place.
- Use Markdown for structure that is visibly there: ## for headings (the article
  title is a separate field, so never use #), - for bullets, 1. for numbered
  lists, **bold**, *italics*, > for pull quotes, and pipe tables for tables.
- Describe a photograph or illustration only if it carries a caption; reproduce
  the caption text itself.
- Reproduce data in charts as a Markdown table when the values are readable.
- Omit page furniture that repeats on every page: running headers and footers,
  page numbers, and watermarks. They are artefacts of pagination, not content.
- If the page begins or ends mid-sentence, reproduce the fragment as it stands
  without completing it.

Output only the Markdown for this page. No preamble, no code fence around the
whole answer, no explanation of what you did."""


# Reasoning models spend their output budget thinking before they answer, and
# that budget is shared with the transcription. On a dense page the thinking can
# eat all of it and the page comes back cut off — so for a job that is pure
# transcription we ask the model not to think at all. This is the vLLM/Qwen
# convention; providers that do not know it reject the request, which is how we
# learn to stop sending it.
NO_THINKING_BODY = {"chat_template_kwargs": {"enable_thinking": False}}

THINK_BLOCK = re.compile(r"<think>.*?</think>\s*", re.DOTALL | re.IGNORECASE)

TRUNCATION_NOTE = (
    "> [Page {number} is incomplete — the model reached its output limit part-way through. "
    "Check this page against the PDF.]"
)


@dataclass
class PdfPage:
    number: int
    text: str
    image_png: bytes | None = None

    @property
    def has_text(self) -> bool:
        return bool(self.text.strip())


@dataclass
class PageResult:
    """One page's transcription, and whether it actually finished."""

    text: str
    truncated: bool = False


class PdfImportError(Exception):
    """Something the person uploading can act on."""


def looks_like_pdf(data: bytes) -> bool:
    return bool(data) and data[:1024].lstrip()[:5] == PDF_MAGIC


def count_pages(data: bytes) -> int:
    from pypdf import PdfReader

    try:
        return len(PdfReader(io.BytesIO(data)).pages)
    except Exception as exc:  # noqa: BLE001 - any parse failure is the same to a user
        raise PdfImportError("That file could not be read as a PDF.") from exc


def extract_pages(data: bytes, max_pages: int, with_images: bool = True) -> list[PdfPage]:
    """Text for every page, plus a rendered image when we can make one."""
    from pypdf import PdfReader

    try:
        reader = PdfReader(io.BytesIO(data))
        total = len(reader.pages)
    except Exception as exc:  # noqa: BLE001
        raise PdfImportError("That file could not be read as a PDF.") from exc

    if total == 0:
        raise PdfImportError("That PDF has no pages.")

    limit = min(total, max_pages)
    pages: list[PdfPage] = []
    for index in range(limit):
        try:
            text = reader.pages[index].extract_text() or ""
        except Exception:  # noqa: BLE001 - a page that will not parse still has an image
            text = ""
        pages.append(PdfPage(number=index + 1, text=text.strip()))

    if with_images:
        for page, image in zip(pages, _render_images(data, limit)):
            page.image_png = image

    return pages


def _render_images(data: bytes, limit: int) -> list[bytes | None]:
    """Page images via pypdfium2, which ships wheels and needs no system poppler."""
    try:
        import pypdfium2
    except ImportError:  # pragma: no cover - only when the extra is missing
        logger.warning("pypdfium2 is not installed; PDF pages will be sent as text only")
        return [None] * limit

    images: list[bytes | None] = []
    document = None
    try:
        document = pypdfium2.PdfDocument(data)
        for index in range(min(limit, len(document))):
            try:
                page = document[index]
                scale = RENDER_SCALE
                width = page.get_width() * scale
                if width > MAX_IMAGE_EDGE:
                    scale = MAX_IMAGE_EDGE / page.get_width()
                bitmap = page.render(scale=scale)
                buffer = io.BytesIO()
                bitmap.to_pil().convert("RGB").save(buffer, "PNG", optimize=True)
                images.append(buffer.getvalue())
            except Exception:  # noqa: BLE001 - fall back to this page's text
                logger.exception("Could not render PDF page %s", index + 1)
                images.append(None)
    except Exception:  # noqa: BLE001 - fall back to text for the whole document
        logger.exception("Could not open the PDF for rendering")
        return [None] * limit
    finally:
        if document is not None:
            try:
                document.close()
            except Exception:  # noqa: BLE001
                pass

    images.extend([None] * (limit - len(images)))
    return images


def _user_content(page: PdfPage, total: int, use_vision: bool) -> list | str:
    header = (
        f"This is page {page.number} of {total}. Transcribe it into Markdown, "
        "following the rules exactly."
    )

    if use_vision and page.image_png:
        parts: list[dict] = [{"type": "text", "text": header}]
        if page.has_text:
            parts.append(
                {
                    "type": "text",
                    "text": (
                        "The text layer extracted from this page is below. Use it to get "
                        "spellings and numbers right, but trust the image for layout and "
                        "for anything the extraction garbled.\n\n"
                        f"---\n{page.text}\n---"
                    ),
                }
            )
        encoded = base64.b64encode(page.image_png).decode("ascii")
        parts.append({"type": "image_url", "image_url": {"url": f"data:image/png;base64,{encoded}"}})
        return parts

    if not page.has_text:
        return (
            f"{header}\n\nThis page has no extractable text and could not be rendered as an "
            "image. Reply with exactly: [this page could not be read]"
        )
    return f"{header}\n\n---\n{page.text}\n---"


def _call_model(page: PdfPage, total: int, settings: dict, *, vision: bool,
                no_thinking: bool, max_tokens: int) -> tuple[str, str, int]:
    """Returns (markdown, finish_reason, reasoning length)."""
    import litellm

    kwargs = {
        "model": settings["model"],
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": _user_content(page, total, vision)},
        ],
        "temperature": 0,
        "max_tokens": max_tokens,
        "timeout": settings.get("timeout", 120),
    }
    if settings.get("api_base"):
        kwargs["api_base"] = settings["api_base"]
    if settings.get("api_key"):
        kwargs["api_key"] = settings["api_key"]
    if no_thinking:
        kwargs["extra_body"] = dict(NO_THINKING_BODY)

    response = litellm.completion(**kwargs)
    choice = response.choices[0]
    content = (choice.message.content or "").strip()
    # Some servers return the thinking inline instead of in its own field.
    content = THINK_BLOCK.sub("", content).strip()
    reasoning = getattr(choice.message, "reasoning_content", None) or ""
    # Not every provider reports a finish reason; absent is treated as complete.
    return content, (getattr(choice, "finish_reason", None) or ""), len(reasoning)


def transcribe_page(page: PdfPage, total: int, settings: dict, state: dict | None = None) -> PageResult:
    """One page in, Markdown out.

    `state` is shared across the pages of one job so a lesson learned on page one
    — that this endpoint accepts (or rejects) the no-thinking hint — is applied
    to the rest without paying for the discovery again.
    """
    state = state if state is not None else {}
    use_vision = bool(settings.get("vision", True)) and page.image_png is not None
    budget = settings.get("max_tokens", 4096)

    preference = settings.get("disable_thinking", "auto")
    if preference is True:
        no_thinking = True
    elif preference is False:
        no_thinking = False
    else:  # auto: whatever we worked out earlier in this job
        no_thinking = bool(state.get("no_thinking"))

    def attempt(vision: bool, quiet: bool, max_tokens: int):
        return _call_model(page, total, settings, vision=vision,
                           no_thinking=quiet, max_tokens=max_tokens)

    try:
        content, finish, reasoning_len = attempt(use_vision, no_thinking, budget)
    except Exception as exc:  # noqa: BLE001 - LiteLLM surfaces many provider errors
        if no_thinking and not state.get("no_thinking_works") and preference is not True:
            # The endpoint may simply not know the hint; forget it and retry.
            logger.warning("Endpoint rejected the no-thinking hint (%s); continuing without it", exc)
            state["no_thinking"] = False
            return transcribe_page(page, total, settings, state)
        if use_vision and page.has_text:
            # A model without vision, or one that refused the image: the text
            # layer is still worth a try before giving up on the page.
            logger.warning("Vision call failed on page %s (%s); retrying as text", page.number, exc)
            try:
                content, finish, reasoning_len = attempt(False, no_thinking, budget)
            except Exception as text_exc:  # noqa: BLE001
                raise PdfImportError(_readable_error(text_exc)) from text_exc
        else:
            raise PdfImportError(_readable_error(exc)) from exc

    if finish != "length":
        if no_thinking:
            state["no_thinking_works"] = True
        elif reasoning_len and preference == "auto" and state.get("no_thinking") is None:
            # This page fitted, but the model is spending its output budget on
            # thinking — a denser page would not. Ask it to stop from here on;
            # if the endpoint objects, the next call quietly reverts.
            logger.info("Model returned %s chars of reasoning; disabling it for the rest", reasoning_len)
            state["no_thinking"] = True
        return PageResult(content)

    # The page was cut off. Reasoning is the usual culprit: it shares the output
    # budget with the answer, so on a dense page there is nothing left.
    logger.warning(
        "Page %s hit the output limit (%s chars of reasoning); recovering", page.number, reasoning_len
    )

    if not no_thinking and state.get("no_thinking") is not False and preference is not False:
        try:
            content, finish, _ = attempt(use_vision, True, budget)
            state["no_thinking"] = True
            state["no_thinking_works"] = True
            if finish != "length":
                return PageResult(content)  # works here — used for the rest too
        except Exception as exc:  # noqa: BLE001 - provider does not support the hint
            logger.warning("No-thinking retry unavailable (%s)", exc)
            state["no_thinking"] = False

    # Still short. Ask for more room, which some endpoints refuse outright
    # because the model's context cannot hold it.
    ceiling = settings.get("max_tokens_ceiling", 0)
    if ceiling > budget:
        try:
            bigger, finish, _ = attempt(use_vision, bool(state.get("no_thinking")), ceiling)
            if finish != "length":
                return PageResult(bigger)
            content = bigger or content
        except Exception as exc:  # noqa: BLE001
            logger.warning("Larger budget refused on page %s (%s)", page.number, exc)

    # Keep what came back, but never pretend the page is complete.
    note = TRUNCATION_NOTE.format(number=page.number)
    return PageResult(f"{content}\n\n{note}".strip(), truncated=True)


def _readable_error(exc: Exception) -> str:
    """Turn a provider exception into one line a person can act on."""
    name = type(exc).__name__
    message = str(exc).strip().splitlines()[0] if str(exc).strip() else name
    lowered = message.lower()

    if "api key" in lowered or "authentication" in lowered or name == "AuthenticationError":
        return "The model rejected the API key. Check the provider key in the environment."
    if "rate limit" in lowered or name == "RateLimitError":
        return "The model is rate limiting the request. Try again in a moment."
    if "timeout" in lowered or name == "Timeout":
        return "The model took too long to answer. Try a smaller PDF or raise LITELLM_TIMEOUT."
    if "not found" in lowered or name == "NotFoundError":
        return f"The model “{message}” was not found. Check LITELLM_MODEL."
    return message[:400]


def combine(pages: list[str]) -> str:
    """Join page transcriptions into one draft."""
    return "\n\n".join(part.strip() for part in pages if part.strip()).strip() + "\n"
