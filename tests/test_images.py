import base64
import io
import sys
import unittest
from pathlib import Path

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.images import (
    DEFAULT_IMAGE_PROMPT,
    ImageValidationError,
    MAX_CHAT_IMAGES,
    MAX_IMAGE_BYTES,
    MAX_IMAGE_WIDTH,
    build_user_message_content,
    extract_user_message_parts,
    normalize_chat_images,
    normalize_image_data_url,
)


def _make_data_url(
    width: int,
    height: int,
    *,
    fmt: str = "JPEG",
    mode: str = "RGB",
    color: tuple[int, ...] = (40, 120, 210),
    exif_orientation: int | None = None,
) -> str:
    img = Image.new(mode, (width, height), color)
    buf = io.BytesIO()
    save_kwargs: dict[str, object] = {}
    if exif_orientation is not None:
        exif = img.getexif()
        exif[274] = exif_orientation  # Orientation tag
        save_kwargs["exif"] = exif.tobytes()
    img.save(buf, format=fmt, **save_kwargs)
    mime = "image/png" if fmt.upper() == "PNG" else "image/jpeg"
    encoded = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:{mime};base64,{encoded}"


def _decode_data_url(data_url: str) -> tuple[str, Image.Image]:
    header, b64 = data_url.split(",", 1)
    mime = header.split(";")[0].split(":", 1)[1]
    raw = base64.b64decode(b64)
    img = Image.open(io.BytesIO(raw))
    img.load()
    return mime, img


class ImageNormalizationTests(unittest.TestCase):
    def test_downscales_wide_image_to_1024_preserving_aspect_ratio(self) -> None:
        src = _make_data_url(2400, 1200, fmt="JPEG")
        result = normalize_image_data_url(src)
        mime, img = _decode_data_url(result)
        self.assertEqual(mime, "image/jpeg")
        self.assertEqual(img.size, (MAX_IMAGE_WIDTH, 512))

    def test_does_not_upscale_smaller_image(self) -> None:
        src = _make_data_url(640, 480, fmt="JPEG")
        result = normalize_image_data_url(src)
        mime, img = _decode_data_url(result)
        self.assertEqual(mime, "image/jpeg")
        self.assertEqual(img.size, (640, 480))

    def test_preserves_alpha_as_png_and_downscales(self) -> None:
        src = _make_data_url(1600, 800, fmt="PNG", mode="RGBA", color=(20, 80, 200, 128))
        result = normalize_image_data_url(src)
        mime, img = _decode_data_url(result)
        self.assertEqual(mime, "image/png")
        self.assertEqual(img.size, (MAX_IMAGE_WIDTH, 512))

    def test_applies_exif_orientation_before_width_check(self) -> None:
        # Stored as 2000x800 with EXIF orientation 6 (90 deg CW) -> true dimensions 800x2000 (width <= 1024)
        src = _make_data_url(2000, 800, fmt="JPEG", exif_orientation=6)
        result = normalize_image_data_url(src)
        _, img = _decode_data_url(result)
        self.assertEqual(img.size, (800, 2000))

    def test_rejects_oversized_payload_above_15mb_limit(self) -> None:
        self.assertEqual(MAX_IMAGE_BYTES, 15 * 1024 * 1024)
        oversized_b64 = base64.b64encode(b"\x00" * (1024 + 1)).decode("ascii")
        with self.assertRaises(ImageValidationError):
            normalize_image_data_url(f"data:image/jpeg;base64,{oversized_b64}", max_bytes=1024)

    def test_rejects_svg_and_corrupt_data_and_too_many_images(self) -> None:
        svg = base64.b64encode(b"<svg xmlns='http://www.w3.org/2000/svg'></svg>").decode("ascii")
        with self.assertRaises(ImageValidationError):
            normalize_image_data_url(f"data:image/svg+xml;base64,{svg}")

        corrupt = base64.b64encode(b"not-a-real-image").decode("ascii")
        with self.assertRaises(ImageValidationError):
            normalize_image_data_url(f"data:image/png;base64,{corrupt}")

        small = _make_data_url(100, 100, fmt="JPEG")
        with self.assertRaises(ImageValidationError):
            normalize_chat_images([small] * (MAX_CHAT_IMAGES + 1))

    def test_multimodal_content_build_and_extract_roundtrip(self) -> None:
        small = normalize_image_data_url(_make_data_url(200, 100, fmt="JPEG"))

        self.assertEqual(build_user_message_content("Привет"), "Привет")
        self.assertEqual(extract_user_message_parts("Привет"), ("Привет", []))

        with_text = build_user_message_content("Что на картинке?", [small])
        self.assertIsInstance(with_text, list)
        self.assertEqual(extract_user_message_parts(with_text), ("Что на картинке?", [small]))

        image_only = build_user_message_content("   ", [small])
        self.assertEqual(extract_user_message_parts(image_only), (DEFAULT_IMAGE_PROMPT, [small]))


if __name__ == "__main__":
    unittest.main()
