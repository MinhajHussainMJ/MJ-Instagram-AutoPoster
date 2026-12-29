from __future__ import annotations

import io
import json
from datetime import datetime, timedelta, timezone

from PIL import Image, ImageOps, UnidentifiedImageError


def parse_captions(raw_captions: str, file_count: int) -> list[str]:
    try:
        captions = json.loads(raw_captions)
    except json.JSONDecodeError as error:
        raise ValueError("Captions must be a JSON array") from error
    if not isinstance(captions, list) or len(captions) != file_count:
        raise ValueError("Provide one caption per image")
    if any(not isinstance(caption, str) or len(caption) > 2200 for caption in captions):
        raise ValueError("Each caption must be text of at most 2,200 characters")
    return captions


def prepare_jpeg(raw: bytes, max_bytes: int) -> bytes:
    if not raw or len(raw) > max_bytes:
        raise ValueError("Image is empty or exceeds the configured size limit")
    try:
        with Image.open(io.BytesIO(raw)) as source:
            if source.format not in {"JPEG", "PNG"}:
                raise ValueError("Only JPG, JPEG, and PNG images are supported")
            image = ImageOps.exif_transpose(source)
            if image.mode in ("RGBA", "LA") or "transparency" in image.info:
                rgba = image.convert("RGBA")
                background = Image.new("RGB", rgba.size, "white")
                background.paste(rgba, mask=rgba.getchannel("A"))
                image = background
            else:
                image = image.convert("RGB")
            output = io.BytesIO()
            image.save(output, format="JPEG", quality=92, optimize=True)
            return output.getvalue()
    except UnidentifiedImageError as error:
        raise ValueError("The uploaded file is not a valid image") from error
    except Image.DecompressionBombError as error:
        raise ValueError("Image dimensions exceed the safe processing limit") from error


def validate_queue_order(existing_ids: list[str], requested_ids: list[str]) -> bool:
    return (
        len(existing_ids) == len(requested_ids)
        and len(set(requested_ids)) == len(requested_ids)
        and set(existing_ids) == set(requested_ids)
    )


def retry_delay_seconds(attempt_count: int) -> int:
    if attempt_count < 1:
        raise ValueError("attempt_count must be positive")
    return min(300 * (2 ** (attempt_count - 1)), 21600)


def token_needs_refresh(
    expires_at: datetime | None,
    now: datetime | None = None,
    refresh_window: timedelta = timedelta(days=7),
) -> bool:
    if expires_at is None:
        return False
    current_time = now or datetime.now(timezone.utc)
    if expires_at.tzinfo is None or current_time.tzinfo is None:
        raise ValueError("Token expiration and current time must be timezone-aware")
    return expires_at <= current_time + refresh_window