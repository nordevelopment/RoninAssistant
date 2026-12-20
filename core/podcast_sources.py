"""Source extraction and ingestion for AI podcasts (files, web URLs, YouTube transcripts)."""

from __future__ import annotations

from dataclasses import dataclass
import io
import ipaddress
import logging
from pathlib import Path
import re
import socket
from typing import Any
from urllib.parse import parse_qs, urlparse
import urllib.request
import uuid
import xml.etree.ElementTree as ET

import config

log = logging.getLogger("pyaiagent.podcast_sources")

SUPPORTED_EXTENSIONS = frozenset({".txt", ".md", ".pdf", ".docx", ".epub", ".fb2"})
URL_RE = re.compile(r"https?://[^\s<>\"'\]\)]+", re.IGNORECASE)
YOUTUBE_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{11}$")
MAX_HTTP_BYTES = 3 * 1024 * 1024
HTTP_TIMEOUT_S = 15.0
MAX_COMBINED_SOURCE_CHARS = 36_000
MAX_PER_SOURCE_CHARS = 24_000
UPLOAD_ID_RE = re.compile(r"^[a-f0-9]{12,32}$")


class SourceIngestionError(ValueError):
    """Raised when an uploaded file or URL cannot be safely ingested."""


@dataclass(frozen=True)
class ExtractedSource:
    id: str
    kind: str  # "file" | "url" | "youtube" | "topic"
    label: str
    ref: str
    text: str

    @property
    def char_count(self) -> int:
        return len(self.text)

    def to_metadata(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "label": self.label,
            "ref": self.ref,
            "char_count": self.char_count,
        }


def normalize_whitespace(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def sanitize_filename(filename: str) -> str:
    name = Path(filename or "document.txt").name
    cleaned = re.sub(r"[^\w.\- ()\u0400-\u04FF]+", "_", name).strip()
    return cleaned or "document.txt"


def extract_text_from_bytes(filename: str, raw: bytes) -> str:
    """Extract clean plain text from supported document formats."""
    ext = Path(filename).suffix.lower()
    if ext not in SUPPORTED_EXTENSIONS:
        raise SourceIngestionError(
            f"Неподдерживаемый формат файла: {ext or 'без расширения'}. "
            f"Поддерживаются: {', '.join(sorted(SUPPORTED_EXTENSIONS))}"
        )
    max_bytes = config.PODCAST_MAX_FILE_MB * 1024 * 1024
    if len(raw) > max_bytes:
        raise SourceIngestionError(
            f"Файл '{filename}' превышает лимит {config.PODCAST_MAX_FILE_MB} МБ."
        )
    if not raw:
        raise SourceIngestionError(f"Файл '{filename}' пустой.")

    if ext in {".txt", ".md"}:
        return _decode_text_bytes(raw)
    if ext == ".pdf":
        return _extract_pdf(raw, filename)
    if ext == ".docx":
        return _extract_docx(raw, filename)
    if ext == ".epub":
        return _extract_epub(raw, filename)
    if ext == ".fb2":
        return _extract_fb2(raw, filename)
    raise SourceIngestionError(f"Формат {ext} не поддерживается.")


def _decode_text_bytes(raw: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-8", "cp1251", "latin-1"):
        try:
            return normalize_whitespace(raw.decode(encoding))
        except UnicodeDecodeError:
            continue
    return normalize_whitespace(raw.decode("utf-8", errors="replace"))


def _extract_pdf(raw: bytes, filename: str) -> str:
    try:
        from pypdf import PdfReader
    except ImportError as exc:
        raise SourceIngestionError("Библиотека pypdf не установлена.") from exc

    try:
        reader = PdfReader(io.BytesIO(raw))
    except Exception as exc:
        raise SourceIngestionError(f"Не удалось прочитать PDF '{filename}': {exc}") from exc

    parts: list[str] = []
    total_chars = 0
    for page in reader.pages[:250]:
        text = page.extract_text() or ""
        if text.strip():
            parts.append(text.strip())
            total_chars += len(text)
            if total_chars >= MAX_PER_SOURCE_CHARS * 2:
                break
    extracted = normalize_whitespace("\n\n".join(parts))
    if not extracted:
        raise SourceIngestionError(f"В PDF '{filename}' не найден текстовый слой.")
    return extracted


def _extract_docx(raw: bytes, filename: str) -> str:
    try:
        from docx import Document
    except ImportError as exc:
        raise SourceIngestionError("Библиотека python-docx не установлена.") from exc

    try:
        doc = Document(io.BytesIO(raw))
    except Exception as exc:
        raise SourceIngestionError(f"Не удалось прочитать DOCX '{filename}': {exc}") from exc

    parts = [p.text.strip() for p in doc.paragraphs if p.text and p.text.strip()]
    for table in doc.tables:
        for row in table.rows:
            row_cells = [cell.text.strip() for cell in row.cells if cell.text and cell.text.strip()]
            if row_cells:
                parts.append(" | ".join(row_cells))
    extracted = normalize_whitespace("\n\n".join(parts))
    if not extracted:
        raise SourceIngestionError(f"В DOCX '{filename}' нет текста.")
    return extracted


def _extract_epub(raw: bytes, filename: str) -> str:
    try:
        from bs4 import BeautifulSoup
        import ebooklib
        from ebooklib import epub
    except ImportError as exc:
        raise SourceIngestionError("Библиотеки ebooklib/beautifulsoup4 не установлены.") from exc

    try:
        book = epub.read_epub(io.BytesIO(raw))
    except Exception as exc:
        raise SourceIngestionError(f"Не удалось прочитать EPUB '{filename}': {exc}") from exc

    parts: list[str] = []
    total_chars = 0
    for item in book.get_items_of_type(ebooklib.ITEM_DOCUMENT):
        soup = BeautifulSoup(item.get_content(), "html.parser")
        for tag in soup(["script", "style", "nav"]):
            tag.decompose()
        text = soup.get_text("\n")
        if text.strip():
            parts.append(text.strip())
            total_chars += len(text)
            if total_chars >= MAX_PER_SOURCE_CHARS * 2:
                break
    extracted = normalize_whitespace("\n\n".join(parts))
    if not extracted:
        raise SourceIngestionError(f"В EPUB '{filename}' не найден текст.")
    return extracted


def _extract_fb2(raw: bytes, filename: str) -> str:
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as exc:
        raise SourceIngestionError(f"Не удалось разобрать FB2 '{filename}': {exc}") from exc

    parts: list[str] = []
    for elem in root.iter():
        tag = elem.tag.split("}")[-1].lower()
        if tag in {"p", "subtitle", "v", "text-author"}:
            chunk = "".join(elem.itertext()).strip()
            if chunk:
                parts.append(chunk)
    extracted = normalize_whitespace("\n\n".join(parts))
    if not extracted:
        raise SourceIngestionError(f"В FB2 '{filename}' не найден текст.")
    return extracted


def extract_youtube_video_id(url: str) -> str | None:
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    if host == "youtu.be":
        vid = parsed.path.lstrip("/").split("/", 1)[0]
        return vid if YOUTUBE_ID_RE.match(vid) else None
    if host in {"youtube.com", "m.youtube.com", "music.youtube.com"}:
        if parsed.path == "/watch":
            vid = (parse_qs(parsed.query).get("v") or [""])[0]
            return vid if YOUTUBE_ID_RE.match(vid) else None
        for prefix in ("/shorts/", "/embed/", "/live/"):
            if parsed.path.startswith(prefix):
                vid = parsed.path[len(prefix) :].split("/", 1)[0]
                return vid if YOUTUBE_ID_RE.match(vid) else None
    return None


def validate_public_http_url(url: str) -> str:
    """Validate URL scheme and block localhost/private/link-local IPs to prevent SSRF."""
    parsed = urlparse(url.strip())
    if parsed.scheme not in {"http", "https"}:
        raise SourceIngestionError(f"Разрешены только http/https ссылки: {url}")
    hostname = (parsed.hostname or "").strip().lower()
    if not hostname:
        raise SourceIngestionError(f"Некорректная ссылка: {url}")
    if hostname in {"localhost", "127.0.0.1", "::1", "0.0.0.0"} or hostname.endswith(".local"):
        raise SourceIngestionError(f"Локальные адреса запрещены: {hostname}")

    try:
        addr_infos = socket.getaddrinfo(hostname, parsed.port or (443 if parsed.scheme == "https" else 80))
    except socket.gaierror as exc:
        raise SourceIngestionError(f"Не удалось разрешить домен {hostname}: {exc}") from exc

    for info in addr_infos:
        ip_str = info[4][0]
        ip_obj = ipaddress.ip_address(ip_str)
        if (
            ip_obj.is_private
            or ip_obj.is_loopback
            or ip_obj.is_link_local
            or ip_obj.is_multicast
            or ip_obj.is_reserved
            or ip_obj.is_unspecified
        ):
            raise SourceIngestionError(f"Доступ к внутреннему IP {ip_str} запрещён.")
    return parsed.geturl()


def fetch_youtube_source(url: str, video_id: str) -> ExtractedSource:
    """Fetch transcript text from a YouTube video."""
    try:
        from youtube_transcript_api import YouTubeTranscriptApi
    except ImportError as exc:
        raise SourceIngestionError("Библиотека youtube-transcript-api не установлена.") from exc

    try:
        api = YouTubeTranscriptApi()
        if hasattr(api, "fetch"):
            fetched = api.fetch(video_id, languages=["ru", "en", "uk", "de", "fr", "es"])
            segments = [getattr(item, "text", "") for item in fetched]
        else:
            raw_list = YouTubeTranscriptApi.get_transcript(video_id, languages=["ru", "en"])
            segments = [str(item.get("text") or "") for item in raw_list]
    except Exception as exc:
        raise SourceIngestionError(f"Не удалось получить субтитры YouTube ({video_id}): {exc}") from exc

    text = normalize_whitespace(" ".join(s.strip() for s in segments if s and s.strip()))
    if not text:
        raise SourceIngestionError(f"Субтитры для видео YouTube ({video_id}) пустые.")
    return ExtractedSource(
        id=uuid.uuid4().hex[:12],
        kind="youtube",
        label=f"YouTube ({video_id})",
        ref=url,
        text=text[: MAX_PER_SOURCE_CHARS * 2],
    )


def fetch_webpage_source(url: str) -> ExtractedSource:
    """Fetch a public web page and extract readable article text."""
    safe_url = validate_public_http_url(url)
    try:
        from bs4 import BeautifulSoup
    except ImportError as exc:
        raise SourceIngestionError("Библиотека beautifulsoup4 не установлена.") from exc

    req = urllib.request.Request(
        safe_url,
        headers={"User-Agent": "RoninAssistantPodcastBot/1.0 (+local)"},
    )
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT_S) as resp:
            content_type = str(resp.headers.get("Content-Type") or "").lower()
            raw = resp.read(MAX_HTTP_BYTES + 1)
    except Exception as exc:
        raise SourceIngestionError(f"Не удалось загрузить страницу {safe_url}: {exc}") from exc

    if len(raw) > MAX_HTTP_BYTES:
        raw = raw[:MAX_HTTP_BYTES]

    if "text/plain" in content_type:
        text = _decode_text_bytes(raw)
        title = urlparse(safe_url).hostname or safe_url
    else:
        soup = BeautifulSoup(raw, "html.parser")
        title_tag = soup.find("title")
        title = normalize_whitespace(title_tag.get_text(" ")) if title_tag else (urlparse(safe_url).hostname or safe_url)
        for noise in soup(["script", "style", "noscript", "svg", "nav", "footer", "header", "aside", "form"]):
            noise.decompose()
        main_node = soup.find("article") or soup.find("main") or soup.body or soup
        text = normalize_whitespace(main_node.get_text("\n"))

    if not text:
        raise SourceIngestionError(f"На странице {safe_url} не найден читаемый текст.")
    return ExtractedSource(
        id=uuid.uuid4().hex[:12],
        kind="url",
        label=title[:140] or safe_url,
        ref=safe_url,
        text=text[: MAX_PER_SOURCE_CHARS * 2],
    )


def extract_urls_from_text(text: str) -> list[str]:
    seen: set[str] = set()
    urls: list[str] = []
    for match in URL_RE.findall(text or ""):
        cleaned = match.rstrip(".,;:!?)")
        if cleaned not in seen:
            seen.add(cleaned)
            urls.append(cleaned)
    return urls


class UploadedSourceStaging:
    """Persists uploaded files before episode creation so WebSocket start commands stay lightweight."""

    def __init__(self, root_dir: Path | None = None) -> None:
        base = Path(root_dir) if root_dir is not None else config.PODCASTS_DIR
        self.staging_dir = (base / ".uploads").resolve()
        self.staging_dir.mkdir(parents=True, exist_ok=True)

    def save_upload(self, filename: str, raw: bytes) -> dict[str, Any]:
        safe_name = sanitize_filename(filename)
        text = extract_text_from_bytes(safe_name, raw)
        upload_id = uuid.uuid4().hex[:16]
        meta_path = self.staging_dir / f"{upload_id}.json"
        text_path = self.staging_dir / f"{upload_id}.txt"
        text_path.write_text(text, encoding="utf-8")
        meta = {
            "id": upload_id,
            "kind": "file",
            "label": safe_name,
            "ref": safe_name,
            "char_count": len(text),
        }
        meta_path.write_text(
            __import__("json").dumps(meta, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return meta

    def load_uploads(self, upload_ids: list[str]) -> list[ExtractedSource]:
        import json

        sources: list[ExtractedSource] = []
        for uid in upload_ids[: config.PODCAST_MAX_UPLOAD_FILES]:
            if not isinstance(uid, str) or not UPLOAD_ID_RE.match(uid):
                continue
            meta_path = self.staging_dir / f"{uid}.json"
            text_path = self.staging_dir / f"{uid}.txt"
            if not meta_path.is_file() or not text_path.is_file():
                continue
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            text = text_path.read_text(encoding="utf-8")
            sources.append(
                ExtractedSource(
                    id=uid,
                    kind="file",
                    label=str(meta.get("label") or uid),
                    ref=str(meta.get("ref") or ""),
                    text=text,
                )
            )
        return sources

    def delete_upload(self, upload_id: str) -> None:
        if not isinstance(upload_id, str) or not UPLOAD_ID_RE.match(upload_id):
            return
        for suffix in (".json", ".txt"):
            path = self.staging_dir / f"{upload_id}{suffix}"
            try:
                if path.is_file():
                    path.unlink()
            except OSError:
                pass


def build_bounded_source_bundle(
    sources: list[ExtractedSource],
    max_total_chars: int = MAX_COMBINED_SOURCE_CHARS,
) -> tuple[str, str]:
    """Combine extracted sources into a bounded context text and human-readable summary."""
    if not sources:
        return "", ""

    per_item_budget = max(1500, max_total_chars // max(1, len(sources)))
    blocks: list[str] = []
    labels: list[str] = []
    remaining = max_total_chars

    for src in sources:
        labels.append(src.label)
        chunk_budget = min(per_item_budget, remaining)
        if chunk_budget <= 200:
            break
        body = src.text.strip()
        if len(body) > chunk_budget:
            head_len = int(chunk_budget * 0.72)
            tail_len = max(0, chunk_budget - head_len - 40)
            body = f"{body[:head_len].rstrip()}\n\n[...фрагмент сокращён...]\n\n{body[-tail_len:].lstrip()}"
        blocks.append(f"### Источник: {src.label} ({src.kind})\n{body}")
        remaining -= len(body)

    summary = ", ".join(labels[:4])
    if len(labels) > 4:
        summary += f" и ещё {len(labels) - 4}"
    return "\n\n".join(blocks), summary
