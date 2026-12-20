"""Voice catalog, provider health diagnostics, and cached voice preview synthesis."""

from __future__ import annotations

import hashlib
from pathlib import Path
import re
import tempfile
import threading
from typing import Any

import config
from core.tts.audio import (
    TARGET_SAMPLE_RATE,
    apply_micro_fades,
    condition_voice_pcm,
    decode_wav_to_pcm_24k,
    ffmpeg_path,
    trim_silence,
    write_wav_atomic,
)
from core.tts.base import TTSError, TTSProvider, TurnSynthTask, VALID_TTS_PROVIDERS
from core.tts.piper_provider import PiperTTSProvider

SAMPLE_KEY_RE = re.compile(r"^[0-9a-f]{20}$")
DEFAULT_RU_PHRASE = "Привет! Это пример голоса ведущего для вашего подкаста."
DEFAULT_EN_PHRASE = "Hello! This is a host voice sample for your podcast."
DEFAULT_HY_PHRASE = "Բարև։ Սա հաղորդավարի ձայնի օրինակ է ձեր փոդքասթի համար։"
MAX_SAMPLE_CHARS = 180


class TTSCatalog:
    """Manages available TTS providers and disk-cached short voice previews."""

    def __init__(
        self,
        *,
        podcasts_dir: Path | None = None,
        providers: dict[str, TTSProvider] | None = None,
    ) -> None:
        base_dir = Path(podcasts_dir) if podcasts_dir is not None else config.PODCASTS_DIR
        self.samples_dir = (base_dir / ".voice_samples").resolve()
        self.samples_dir.mkdir(parents=True, exist_ok=True)
        self._providers: dict[str, TTSProvider] = (
            dict(providers)
            if providers is not None
            else {
                "piper": PiperTTSProvider()
            }
        )
        self._sample_locks: dict[str, threading.Lock] = {
            name: threading.Lock() for name in self._providers
        }

    def get_provider(self, name: str) -> TTSProvider:
        norm = str(name or "").strip().lower()
        provider = self._providers.get(norm)
        if provider is None:
            raise TTSError(
                f"Неизвестный TTS-движок: {name!r}. Доступны: {', '.join(sorted(self._providers))}"
            )
        return provider

    def get_catalog_payload(self) -> dict[str, Any]:
        ffmpeg_ok = bool(ffmpeg_path())
        providers_payload: dict[str, Any] = {}
        for name, provider in self._providers.items():
            ok, reason = provider.is_available()
            voices = provider.list_voices() if ok else []
            providers_payload[name] = {
                "id": name,
                "label": "Piper TTS" if name == "piper" else name,
                "available": bool(ok and ffmpeg_ok),
                "reason": "" if (ok and ffmpeg_ok) else (reason or "ffmpeg не найден в PATH"),
                "voices": voices,
            }

        default_provider = next(
            (name for name, info in providers_payload.items() if info["available"]),
            "piper",
        )
        return {
            "ffmpeg_available": ffmpeg_ok,
            "default_provider": default_provider,
            "providers": providers_payload,
        }

    def sample_file(self, key: str) -> Path:
        if not isinstance(key, str) or not SAMPLE_KEY_RE.match(key):
            raise FileNotFoundError("Некорректный ключ образца.")
        path = self.samples_dir / f"{key}.wav"
        if not path.is_file():
            raise FileNotFoundError("Образец голоса не найден.")
        return path

    def make_sample(
        self,
        *,
        provider_name: str,
        voice: str,
        speed: float = 1.05,
        text: str = "",
        lang: str = "ru",
    ) -> dict[str, Any]:
        norm_provider = str(provider_name or "piper").strip().lower()
        if norm_provider not in VALID_TTS_PROVIDERS or norm_provider not in self._providers:
            raise TTSError(f"Неподдерживаемый TTS-движок: {provider_name!r}")
        if isinstance(speed, bool) or not isinstance(speed, (int, float)) or not (0.6 <= float(speed) <= 1.8):
            raise TTSError("Скорость речи должна быть в диапазоне от 0.6 до 1.8.")

        provider = self._providers[norm_provider]
        ok, reason = provider.is_available()
        if not ok:
            raise TTSError(reason)

        valid_voices = {v["id"] for v in provider.list_voices()}
        if voice not in valid_voices:
            raise TTSError(f"Голос {voice!r} не найден в {norm_provider}.")

        phrase = (text or "").strip()[:MAX_SAMPLE_CHARS]
        effective_lang = (lang or "ru").strip().lower()
        if not phrase:
            if voice.lower().startswith("en_"):
                phrase = DEFAULT_EN_PHRASE
                effective_lang = "en"
            elif voice.lower().startswith("hy_"):
                phrase = DEFAULT_HY_PHRASE
            else:
                phrase = DEFAULT_EN_PHRASE if effective_lang == "en" else DEFAULT_RU_PHRASE

        if effective_lang not in {"ru", "en"}:
            effective_lang = "en" if voice.lower().startswith("en_") else "ru"

        cache_seed = f"v1|{norm_provider}|{voice}|{float(speed):.2f}|{effective_lang}|{phrase}"
        key = hashlib.sha256(cache_seed.encode("utf-8")).hexdigest()[:20]
        target = self.samples_dir / f"{key}.wav"

        if not target.is_file():
            lock = self._sample_locks.setdefault(norm_provider, threading.Lock())
            with lock:
                if not target.is_file():
                    with tempfile.TemporaryDirectory(dir=self.samples_dir) as tmp:
                        tmp_dir = Path(tmp)
                        task = TurnSynthTask(
                            index=0,
                            speaker="a",
                            speaker_name="Sample",
                            text=phrase,
                            say=phrase,
                            provider=norm_provider,
                            voice=voice,
                            speed=float(speed),
                            lang=effective_lang,
                        )
                        wav_map = provider.synthesize_turns([task], tmp_dir)
                        pcm = decode_wav_to_pcm_24k(wav_map[0], sample_rate=TARGET_SAMPLE_RATE)
                        pcm = trim_silence(pcm, sr=TARGET_SAMPLE_RATE)
                        pcm = apply_micro_fades(pcm, sr=TARGET_SAMPLE_RATE)
                        pcm = condition_voice_pcm(pcm, sr=TARGET_SAMPLE_RATE)
                        write_wav_atomic(pcm, TARGET_SAMPLE_RATE, target)

        return {
            "key": key,
            "url": f"/api/podcasts/voice-samples/{key}.wav",
            "text": phrase,
        }
