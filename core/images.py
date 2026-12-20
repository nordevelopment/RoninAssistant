"""Image validation, EXIF normalization, and downscaling for multimodal chat messages."""

from __future__ import annotations

import base64
import binascii
import io
import re
from typing import Any

from PIL import Image, ImageOps, UnidentifiedImageError

MAX_IMAGE_BYTES = 15 * 1024 * 1024
MAX_IMAGE_WIDTH = 1024
MAX_CHAT_IMAGES = 4
DEFAULT_IMAGE_PROMPT = "Распознай содержимое изображения."

ALLOWED_INPUT_MIME_TYPES = frozenset(
    {
        "image/jpeg",
        "image/jpg",
        "image/png",
        "image/webp",
        "image/gif",
        "image/bmp",
    }
)

_DATA_URL_RE = re.compile(r"^data:(image/[a-zA-Z0-9.+-]+);base64,(.+)$", re.DOTALL)


class ImageValidationError(ValueError):
    """Raised when an uploaded image violates size, format, or decoding constraints."""


def _has_alpha(img: Image.Image) -> bool:
    if img.mode in ("RGBA", "LA", "PA"):
        alpha = img.getchannel("A")
        extrema = alpha.getextrema()
        return isinstance(extrema, tuple) and extrema[0] < 255
    if img.mode == "P" and "transparency" in img.info:
        return True
    return False


def normalize_image_data_url(
    data_url: str,
    *,
    max_bytes: int = MAX_IMAGE_BYTES,
    max_width: int = MAX_IMAGE_WIDTH,
) -> str:
    """Validate a base64 image data URL, enforce max_bytes, fix EXIF, and downscale width to max_width."""
    if not isinstance(data_url, str) or not data_url.strip():
        raise ImageValidationError("Изображение не передано.")

    match = _DATA_URL_RE.match(data_url.strip())
    if not match:
        raise ImageValidationError("Некорректный формат изображения (ожидается data:image/...;base64,...).")

    mime_type = match.group(1).lower()
    if mime_type not in ALLOWED_INPUT_MIME_TYPES:
        raise ImageValidationError(f"Неподдерживаемый формат изображения: {mime_type}.")

    b64_payload = "".join(match.group(2).split())
    max_b64_len = ((max_bytes + 2) // 3) * 4 + 4
    if len(b64_payload) > max_b64_len:
        limit_mb = max_bytes / (1024 * 1024)
        raise ImageValidationError(f"Размер изображения превышает лимит {limit_mb:.0f} МБ.")

    try:
        raw_bytes = base64.b64decode(b64_payload, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ImageValidationError("Не удалось декодировать base64 изображения.") from exc

    if not raw_bytes:
        raise ImageValidationError("Файл изображения пустой.")
    if len(raw_bytes) > max_bytes:
        limit_mb = max_bytes / (1024 * 1024)
        raise ImageValidationError(f"Размер изображения превышает лимит {limit_mb:.0f} МБ.")

    try:
        with Image.open(io.BytesIO(raw_bytes)) as opened:
            opened.load()
            img = ImageOps.exif_transpose(opened)
            if img.width <= 0 or img.height <= 0:
                raise ImageValidationError("Некорректные размеры изображения.")

            if img.width > max_width:
                new_height = max(1, round(img.height * max_width / img.width))
                img = img.resize((max_width, new_height), Image.Resampling.LANCZOS)

            output = io.BytesIO()
            if _has_alpha(img):
                out_mime = "image/png"
                img.convert("RGBA").save(output, format="PNG", optimize=True)
            else:
                out_mime = "image/jpeg"
                rgb = img.convert("RGB")
                rgb.save(output, format="JPEG", quality=90, subsampling=0, optimize=True)
    except ImageValidationError:
        raise
    except Image.DecompressionBombError as exc:
        raise ImageValidationError("Изображение имеет слишком высокое разрешение.") from exc
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise ImageValidationError("Файл не является корректным изображением.") from exc

    encoded = base64.b64encode(output.getvalue()).decode("ascii")
    return f"data:{out_mime};base64,{encoded}"


def normalize_chat_images(
    raw_images: Any,
    *,
    max_count: int = MAX_CHAT_IMAGES,
    max_bytes: int = MAX_IMAGE_BYTES,
    max_width: int = MAX_IMAGE_WIDTH,
) -> list[str]:
    """Validate and normalize a list of chat image attachments into compact data URLs."""
    if raw_images is None:
        return []
    if not isinstance(raw_images, list):
        raise ImageValidationError("Поле 'images' должно быть списком изображений.")
    if len(raw_images) > max_count:
        raise ImageValidationError(f"Можно прикрепить не более {max_count} изображений за одно сообщение.")

    normalized: list[str] = []
    for item in raw_images:
        if isinstance(item, str):
            raw_url = item
        elif isinstance(item, dict):
            raw_url = item.get("data_url") or item.get("url") or ""
        else:
            raise ImageValidationError("Некорректный элемент в списке изображений.")
        normalized.append(
            normalize_image_data_url(raw_url, max_bytes=max_bytes, max_width=max_width)
        )
    return normalized


def build_user_message_content(text: str, images: list[str] | None = None) -> str | list[dict[str, Any]]:
    """Build an OpenAI-compatible user message content payload (plain text or multimodal parts)."""
    if not images:
        return text
    parts: list[dict[str, Any]] = []
    clean_text = text.strip()
    parts.append({"type": "text", "text": clean_text or DEFAULT_IMAGE_PROMPT})
    for data_url in images:
        parts.append({"type": "image_url", "image_url": {"url": data_url}})
    return parts


def extract_user_message_parts(content: Any) -> tuple[str, list[str]]:
    """Extract display text and image URLs from a stored OpenAI user message content value."""
    if isinstance(content, str):
        return content, []
    if not isinstance(content, list):
        return "", []

    text_chunks: list[str] = []
    images: list[str] = []
    for part in content:
        if not isinstance(part, dict):
            continue
        part_type = part.get("type")
        if part_type == "text":
            piece = part.get("text")
            if isinstance(piece, str) and piece:
                text_chunks.append(piece)
        elif part_type == "image_url":
            image_obj = part.get("image_url")
            url = image_obj.get("url") if isinstance(image_obj, dict) else image_obj
            if isinstance(url, str) and url.startswith("data:image/"):
                images.append(url)
    return "\n".join(text_chunks), images
