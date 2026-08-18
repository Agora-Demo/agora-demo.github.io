"""Image uploads: validate, strip metadata, resize, store.

Storage sits behind a three-method interface (`save` / `open` / `delete`) so the
Postgres-backed default can be swapped for an S3-compatible driver later without
touching any caller. See plans/assembly-flask-rewrite.md §5.

Phase 3 decision on SVG: the plan left it open ("drop SVG if that feels like more
surface than it's worth"). We dropped it. Uploads are raster only — writing a
trustworthy SVG sanitizer is a real project, charts come from the ``` chart ```
fence rather than uploaded vectors, and PNG covers the logo case. To re-enable,
add the type here and sanitize before `save()`.
"""

from __future__ import annotations

import hashlib
from io import BytesIO
from typing import Iterable, Optional

from PIL import Image, ImageOps, UnidentifiedImageError
from sqlalchemy import select

from .extensions import db
from .models import Article, Media, MediaVariant, MemberProfile, VARIANT_WIDTHS

# Pillow identifies formats by content, so the browser-supplied content type and
# the filename extension are never trusted.
ALLOWED_FORMATS = {
    "JPEG": ("image/jpeg", "jpg"),
    "PNG": ("image/png", "png"),
    "WEBP": ("image/webp", "webp"),
    "GIF": ("image/gif", "gif"),
}
# Animated GIFs are stored as-is; resizing would flatten them to one frame.
NO_VARIANTS = {"GIF"}
MAX_PIXELS = 50_000_000


class UploadError(ValueError):
    """Rejected upload, with a message written for the person uploading."""


class Storage:
    """Interface. `save` returns the stored variant rows for a Media row."""

    def save(self, media: Media, name: str, data: bytes, mime_type: str,
             width: Optional[int], height: Optional[int]) -> MediaVariant:
        raise NotImplementedError

    def open(self, media: Media, name: str) -> bytes:
        raise NotImplementedError

    def delete(self, media: Media) -> None:
        raise NotImplementedError


class PostgresStorage(Storage):
    """Default driver: bytes live in `media_variants`, inside the one backed-up service."""

    def save(self, media: Media, name: str, data: bytes, mime_type: str,
             width: Optional[int], height: Optional[int]) -> MediaVariant:
        variant = MediaVariant(
            media=media,
            name=name,
            mime_type=mime_type,
            width=width,
            height=height,
            byte_size=len(data),
            data=data,
        )
        db.session.add(variant)
        return variant

    def open(self, media: Media, name: str) -> bytes:
        return media.best_variant(name).data

    def delete(self, media: Media) -> None:
        # Variants cascade with the Media row.
        db.session.delete(media)


storage: Storage = PostgresStorage()


def _open_image(data: bytes) -> Image.Image:
    try:
        probe = Image.open(BytesIO(data))
        probe.verify()  # cheap structural check; consumes the file object
        image = Image.open(BytesIO(data))
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        raise UploadError("That file is not an image we can read. Use JPEG, PNG, WebP, or GIF.") from exc

    if image.format not in ALLOWED_FORMATS:
        raise UploadError(
            f"{image.format or 'That file type'} is not supported. Use JPEG, PNG, WebP, or GIF."
        )
    if image.width * image.height > MAX_PIXELS:
        raise UploadError("That image has too many pixels. Resize it below 50 megapixels first.")
    return image


def _encode(image: Image.Image, fmt: str) -> bytes:
    """Re-encode without metadata. Re-encoding is what strips EXIF."""
    buffer = BytesIO()
    if fmt == "JPEG":
        if image.mode not in ("RGB", "L"):
            image = image.convert("RGB")
        image.save(buffer, "JPEG", quality=82, optimize=True, progressive=True)
    elif fmt == "PNG":
        image.save(buffer, "PNG", optimize=True)
    elif fmt == "WEBP":
        image.save(buffer, "WEBP", quality=82, method=4)
    else:
        image.save(buffer, fmt)
    return buffer.getvalue()


def process_upload(
    data: bytes,
    filename: str,
    uploaded_by_id: Optional[int] = None,
    alt_text: str = "",
) -> tuple[Media, bool]:
    """Validate, strip metadata, resize, store.

    Returns (media, created). Identical bytes reuse the existing row.
    """
    if not data:
        raise UploadError("That file is empty.")

    digest = hashlib.sha256(data).hexdigest()
    existing = db.session.scalar(select(Media).where(Media.sha256 == digest))
    if existing is not None:
        if alt_text and not existing.alt_text:
            existing.alt_text = alt_text
        return existing, False

    image = _open_image(data)
    fmt = image.format
    mime_type, extension = ALLOWED_FORMATS[fmt]

    # Honour the EXIF orientation flag before dropping the metadata that carries it.
    image = ImageOps.exif_transpose(image)

    stem = (filename or "image").rsplit("/", 1)[-1].rsplit(".", 1)[0]
    from .utils import slugify

    safe_name = f"{slugify(stem) or 'image'}.{extension}"

    media = Media(
        filename=safe_name,
        mime_type=mime_type,
        byte_size=len(data),
        width=image.width,
        height=image.height,
        sha256=digest,
        alt_text=alt_text,
        uploaded_by_id=uploaded_by_id,
    )
    db.session.add(media)

    if fmt in NO_VARIANTS:
        storage.save(media, "original", data, mime_type, image.width, image.height)
        return media, True

    original_bytes = _encode(image, fmt)
    media.byte_size = len(original_bytes)
    storage.save(media, "original", original_bytes, mime_type, image.width, image.height)

    for name, target_width in sorted(VARIANT_WIDTHS.items(), key=lambda item: item[1]):
        if image.width <= target_width:
            continue  # never upscale
        height = max(1, round(image.height * target_width / image.width))
        resized = image.resize((target_width, height), Image.LANCZOS)
        storage.save(media, name, _encode(resized, fmt), mime_type, target_width, height)

    return media, True


def references_to(media: Media) -> list[str]:
    """Human-readable list of what still uses this image. Empty means safe to delete."""
    used: list[str] = []
    needle = f"/media/{media.id}/"

    articles = db.session.scalars(
        select(Article).where(Article.deleted_at.is_(None), Article.body_markdown.contains(needle))
    ).all()
    used.extend(f"the article “{article.title}”" for article in articles)

    thumbs = db.session.scalars(
        select(Article).where(Article.deleted_at.is_(None), Article.thumbnail_id == media.id)
    ).all()
    used.extend(f"the thumbnail of “{article.title}”" for article in thumbs)

    profiles = db.session.scalars(
        select(MemberProfile).where(MemberProfile.photo_id == media.id)
    ).all()
    used.extend(f"the member profile of {profile.name}" for profile in profiles)

    return used


def delete_media(media: Media) -> None:
    storage.delete(media)


def humanize_bytes(size: int) -> str:
    value = float(size or 0)
    for unit in ("B", "KB", "MB"):
        if value < 1024 or unit == "MB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} MB"


def search_media(query: str = "") -> Iterable[Media]:
    stmt = select(Media).order_by(Media.created_at.desc())
    if query:
        like = f"%{query.strip()}%"
        stmt = stmt.where(Media.filename.ilike(like) | Media.alt_text.ilike(like))
    return db.session.scalars(stmt).all()
