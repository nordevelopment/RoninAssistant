"""FastAPI HTTP routes for podcast source uploads, TTS voices/samples, and MP3 streaming/download."""

from __future__ import annotations

import asyncio
from pathlib import Path
import re
import subprocess
import sys
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel

import config
from core.podcast_sources import SourceIngestionError
from core.podcast_store import is_valid_podcast_id
from core.tts import TTSError

router = APIRouter(prefix="/api/podcasts", tags=["podcasts"])


class VoiceSampleRequest(BaseModel):
    provider: str = "piper"
    voice: str
    speed: float = 1.05
    text: str = ""
    lang: str = "ru"


def _get_bridge(request: Request):
    bridge = getattr(request.app.state, "bridge", None)
    if bridge is None:
        raise HTTPException(status_code=503, detail="Bridge is not initialized")
    return bridge


def _safe_download_filename(title: str, podcast_id: str) -> str:
    slug = re.sub(r"[^\w\s\-().\u0400-\u04FF]+", "", title or "").strip()
    slug = re.sub(r"\s+", " ", slug)[:80].strip(" .-_")
    return f"{slug or podcast_id}.mp3"


@router.get("/voices")
async def get_voices(request: Request) -> dict[str, Any]:
    bridge = _get_bridge(request)
    return await asyncio.to_thread(bridge.tts_catalog.get_catalog_payload)


@router.post("/voice-sample")
async def create_voice_sample(payload: VoiceSampleRequest, request: Request) -> dict[str, Any]:
    bridge = _get_bridge(request)
    try:
        return await asyncio.to_thread(
            bridge.tts_catalog.make_sample,
            provider_name=payload.provider,
            voice=payload.voice,
            speed=payload.speed,
            text=payload.text,
            lang=payload.lang,
        )
    except TTSError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


@router.get("/voice-samples/{sample_key}.wav")
async def get_voice_sample(sample_key: str, request: Request) -> FileResponse:
    bridge = _get_bridge(request)
    try:
        path = bridge.tts_catalog.sample_file(sample_key)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None
    return FileResponse(path, media_type="audio/wav")


@router.post("/sources/upload")
async def upload_sources(
    request: Request,
    files: list[UploadFile] = File(...),
) -> dict[str, Any]:
    bridge = _get_bridge(request)
    if not files:
        raise HTTPException(status_code=400, detail="Файлы не переданы.")
    if len(files) > config.PODCAST_MAX_UPLOAD_FILES:
        raise HTTPException(
            status_code=400,
            detail=f"Можно загрузить не более {config.PODCAST_MAX_UPLOAD_FILES} файлов за раз.",
        )

    saved: list[dict[str, Any]] = []
    max_bytes = config.PODCAST_MAX_FILE_MB * 1024 * 1024
    for upload in files:
        filename = upload.filename or "document.txt"
        raw = await upload.read(max_bytes + 1)
        if len(raw) > max_bytes:
            raise HTTPException(
                status_code=413,
                detail=f"Файл '{filename}' превышает лимит {config.PODCAST_MAX_FILE_MB} МБ.",
            )
        try:
            meta = await asyncio.to_thread(bridge.upload_staging.save_upload, filename, raw)
        except SourceIngestionError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        saved.append(meta)

    return {"files": saved}


@router.delete("/sources/{upload_id}")
async def delete_uploaded_source(upload_id: str, request: Request) -> dict[str, Any]:
    bridge = _get_bridge(request)
    bridge.upload_staging.delete_upload(upload_id)
    return {"ok": True}


def _resolve_episode_mp3(bridge: Any, podcast_id: str) -> tuple[dict[str, Any], Path]:
    if not is_valid_podcast_id(podcast_id):
        raise HTTPException(status_code=400, detail="Некорректный ID выпуска.")
    podcast = bridge.podcast_store.get_podcast(podcast_id)
    if podcast is None:
        raise HTTPException(status_code=404, detail="Выпуск подкаста не найден.")
    audio_path = Path(str(podcast.get("audio_path") or ""))
    if not audio_path.is_file():
        raise HTTPException(status_code=404, detail="Аудиофайл выпуска ещё не готов или удалён.")
    return podcast, audio_path


@router.get("/{podcast_id}/audio")
async def stream_podcast_audio(podcast_id: str, request: Request) -> FileResponse:
    """Serve episode MP3 with Starlette FileResponse (supports HTTP Range / 206 seeking natively)."""
    bridge = _get_bridge(request)
    _podcast, audio_path = _resolve_episode_mp3(bridge, podcast_id)
    return FileResponse(audio_path, media_type="audio/mpeg")


@router.get("/{podcast_id}/download")
async def download_podcast_audio(podcast_id: str, request: Request) -> FileResponse:
    bridge = _get_bridge(request)
    podcast, audio_path = _resolve_episode_mp3(bridge, podcast_id)
    download_name = _safe_download_filename(str(podcast.get("title") or ""), podcast_id)
    ascii_fallback = f"podcast-{podcast_id}.mp3"
    encoded_utf8 = quote(download_name)
    headers = {
        "Content-Disposition": f"attachment; filename=\"{ascii_fallback}\"; filename*=UTF-8''{encoded_utf8}"
    }
    return FileResponse(audio_path, media_type="audio/mpeg", headers=headers)


@router.post("/{podcast_id}/open-folder")
async def open_podcast_folder(podcast_id: str, request: Request) -> dict[str, Any]:
    bridge = _get_bridge(request)
    _podcast, audio_path = _resolve_episode_mp3(bridge, podcast_id)
    target_dir = audio_path.parent
    try:
        if sys.platform == "win32":
            subprocess.Popen(["explorer.exe", f"/select,{audio_path}"])
        elif sys.platform == "darwin":
            subprocess.Popen(["open", "-R", str(audio_path)])
        else:
            subprocess.Popen(["xdg-open", str(target_dir)])
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"Не удалось открыть папку: {exc}") from None
    return {"ok": True, "path": str(target_dir)}
