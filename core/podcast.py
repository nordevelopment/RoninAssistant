"""Six-stage AI Podcast generation runner: Ingest -> Plan -> Script -> Fact-check -> Synthesize -> Master."""

from __future__ import annotations

import json
import logging
from pathlib import Path
import re
import shutil
import threading
from typing import Any, Callable

from core.agent import EventCallback
from core.podcast_sources import (
    ExtractedSource,
    UploadedSourceStaging,
    build_bounded_source_bundle,
    extract_urls_from_text,
    extract_youtube_video_id,
    fetch_webpage_source,
    fetch_youtube_source,
)
from core.podcast_store import (
    PodcastStore,
    VALID_DURATION_PRESETS,
    VALID_LANGUAGES,
    VALID_PODCAST_STYLES,
)
from core.tts import (
    HostVoiceConfig,
    TTSCancelledError,
    TTSCatalog,
    TTSError,
    TurnSynthTask,
    VALID_TTS_PROVIDERS,
    master_podcast_turns,
)

log = logging.getLogger("pyaiagent.podcast")

DEFAULT_PODCAST_TEMPERATURE = 0.65

DURATION_CONFIG: dict[str, dict[str, Any]] = {
    "5m": {"label": "5 мин", "min_turns": 16, "max_turns": 22, "target_words": 720, "sections": 3, "passes": 1},
    "10m": {"label": "10 мин", "min_turns": 30, "max_turns": 40, "target_words": 1400, "sections": 4, "passes": 1},
    "20m": {"label": "20 мин", "min_turns": 54, "max_turns": 70, "target_words": 2700, "sections": 6, "passes": 2},
}

STYLE_INSTRUCTIONS: dict[str, dict[str, str]] = {
    "simple": {
        "ru": (
            "Формат: «Простыми словами» для слушателя, который впервые слышит о теме. "
            "Ведущий A объясняет ясно, с бытовыми аналогиями и конкретными примерами. "
            "Ведущий B задает живые уточняющие вопросы, просит расшифровать термины и подводит промежуточные итоги."
        ),
        "en": (
            "Format: 'In plain words' for a newcomer. Host A explains clearly using everyday analogies "
            "and concrete examples. Host B asks curious follow-up questions, clarifies jargon, and summarizes takeaways."
        ),
    },
    "deep": {
        "ru": (
            "Формат: «Глубокий разбор». Раскрывайте причины, механизмы работы, конкретные цифры, "
            "ограничения и неочевидные нюансы. Ведущий A раскладывает систему по полочкам, "
            "Ведущий B копает вглубь, спрашивает «почему так» и проверяет крайние случаи."
        ),
        "en": (
            "Format: 'Deep dive'. Explore root causes, mechanisms, numbers, tradeoffs, and edge cases. "
            "Host A breaks down the system rigorously; Host B probes deeper and tests edge cases."
        ),
    },
    "debate": {
        "ru": (
            "Формат: «Спор двух мнений». Ведущие занимают разные, но аргументированные позиции. "
            "Ведущий A защищает основной тезис и плюсы подхода, Ведущий B оппонирует, приводит контрпримеры "
            "и вскрывает риски. Без грубости, но с живым столкновением аргументов и честными выводами в финале."
        ),
        "en": (
            "Format: 'Two-sided debate'. Hosts hold distinct, well-reasoned positions. "
            "Host A argues the core thesis and strengths; Host B challenges assumptions with counter-examples "
            "and risks, concluding with nuanced takeaways."
        ),
    },
}

_MARKDOWN_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_CODE_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)
_CYRILLIC_RE = re.compile(r"[а-яА-ЯёЁ]")
_LATIN_RE = re.compile(r"[a-zA-Z]")


class PodcastCancelledError(Exception):
    """Raised when an active podcast generation run is cancelled."""


def detect_language(requested: str, text: str) -> str:
    norm = (requested or "auto").strip().lower()
    if norm in {"ru", "en"}:
        return norm
    cyr = len(_CYRILLIC_RE.findall(text or ""))
    lat = len(_LATIN_RE.findall(text or ""))
    if cyr == 0 and lat > 0:
        return "en"
    if cyr >= max(1, int(lat * 0.2)):
        return "ru"
    return "en" if lat > 0 else "ru"


def sanitize_spoken_text(text: str) -> str:
    """Clean markdown/URLs/stage directions so TTS never reads raw formatting characters."""
    cleaned = _MARKDOWN_LINK_RE.sub(r"\1", text or "")
    cleaned = re.sub(r"https?://\S+", "", cleaned)
    cleaned = re.sub(r"[*_`#~^<>|]+", " ", cleaned)
    cleaned = re.sub(r"\[[^\]]{1,40}\]", " ", cleaned)  # strip stage cues like [laughs]
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def extract_json_object(raw_text: str) -> dict[str, Any]:
    """Parse a JSON object from raw LLM output, tolerating markdown code fences."""
    text = (raw_text or "").strip()
    if not text:
        raise ValueError("Модель вернула пустой ответ.")

    fence = _CODE_FENCE_RE.search(text)
    if fence:
        text = fence.group(1).strip()

    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass

    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        parsed = json.loads(text[start : end + 1])
        if isinstance(parsed, dict):
            return parsed

    raise ValueError("Не удалось разобрать JSON-объект из ответа модели.")


def _normalize_host_config(
    raw: dict[str, Any],
    *,
    default_name: str,
    default_role: str,
    default_provider: str,
    default_voice: str,
) -> HostVoiceConfig:
    name = str(raw.get("name") or default_name).strip()[:40] or default_name
    role = str(raw.get("role") or default_role).strip()[:40] or default_role
    provider = str(raw.get("provider") or default_provider).strip().lower()
    if provider not in VALID_TTS_PROVIDERS:
        raise ValueError(f"Неподдерживаемый TTS-движок для ведущего '{name}': {provider!r}")
    voice = str(raw.get("voice") or default_voice).strip()
    if not voice:
        raise ValueError(f"Не выбран голос для ведущего '{name}'.")
    try:
        speed = float(raw.get("speed", 1.05))
    except (TypeError, ValueError):
        speed = 1.05
    speed = max(0.7, min(1.6, round(speed, 2)))
    return HostVoiceConfig(name=name, role=role, provider=provider, voice=voice, speed=speed)


class PodcastRunner:
    """Thread-safe podcast generation orchestrator with live progress events and cancellation."""

    def __init__(
        self,
        *,
        store: PodcastStore,
        tts_catalog: TTSCatalog,
        upload_staging: UploadedSourceStaging,
        client_getter: Callable[[], Any],
        default_model_getter: Callable[[], str],
        on_event: EventCallback | None = None,
    ) -> None:
        self.store = store
        self.tts_catalog = tts_catalog
        self.upload_staging = upload_staging
        self._client_getter = client_getter
        self._default_model_getter = default_model_getter
        self.on_event = on_event

        self._run_lock = threading.Lock()
        self._cancel_event = threading.Event()
        self._running_podcast_id: str | None = None

    @property
    def is_running(self) -> bool:
        with self._run_lock:
            return self._running_podcast_id is not None

    @property
    def running_podcast_id(self) -> str | None:
        with self._run_lock:
            return self._running_podcast_id

    def cancel(self) -> bool:
        if not self.is_running:
            return False
        self._cancel_event.set()
        return True

    def _emit(self, payload: dict[str, Any]) -> None:
        if self.on_event is not None:
            try:
                self.on_event(payload)
            except Exception:
                log.debug("Podcast event callback failed", exc_info=True)

    def _check_cancelled(self) -> None:
        if self._cancel_event.is_set():
            raise PodcastCancelledError("Генерация подкаста отменена пользователем.")

    def _set_stage(self, podcast_id: str, stage: str, detail: str, progress: float) -> None:
        self.store.update_podcast(podcast_id, stage=stage, stage_detail=detail)
        self._emit(
            {
                "type": "podcast_stage",
                "podcast_id": podcast_id,
                "stage": stage,
                "detail": detail,
                "progress": round(max(0.0, min(1.0, progress)), 3),
            }
        )

    def _call_json_llm(
        self,
        *,
        model: str,
        messages: list[dict[str, str]],
        max_tokens: int = 4096,
        temperature: float = DEFAULT_PODCAST_TEMPERATURE,
    ) -> dict[str, Any]:
        self._check_cancelled()
        client = self._client_getter()

        last_err: Exception | None = None
        active_messages = list(messages)
        for attempt in range(2):
            self._check_cancelled()
            kwargs: dict[str, Any] = {
                "model": model,
                "messages": active_messages,
                "temperature": temperature,
                "max_tokens": max_tokens,
            }
            if attempt == 0:
                kwargs["response_format"] = {"type": "json_object"}
            try:
                resp = client.chat.completions.create(**kwargs)
            except Exception as exc:
                if "response_format" in kwargs:
                    kwargs.pop("response_format", None)
                    resp = client.chat.completions.create(**kwargs)
                else:
                    raise exc

            choice = resp.choices[0] if getattr(resp, "choices", None) else None
            content = str(getattr(getattr(choice, "message", None), "content", "") or "")
            try:
                return extract_json_object(content)
            except Exception as exc:
                last_err = exc
                active_messages = [
                    *messages,
                    {"role": "assistant", "content": content[:2000]},
                    {
                        "role": "user",
                        "content": (
                            "Your previous output was not valid JSON. Return ONLY a valid JSON object "
                            "matching the exact requested schema without markdown or extra commentary."
                        ),
                    },
                ]
        raise RuntimeError(f"Модель не вернула валидный JSON: {last_err}")

    def validate_request(
        self,
        *,
        topic: str,
        upload_ids: list[str],
        duration_preset: str,
        style: str,
        language: str,
        host_a: dict[str, Any],
        host_b: dict[str, Any],
    ) -> tuple[str, str, str, HostVoiceConfig, HostVoiceConfig]:
        clean_topic = (topic or "").strip()
        if not clean_topic and not upload_ids:
            raise ValueError("Укажите тему, ссылку или загрузите хотя бы один файл.")

        norm_duration = duration_preset if duration_preset in VALID_DURATION_PRESETS else "10m"
        norm_style = style if style in VALID_PODCAST_STYLES else "simple"
        norm_lang = language if language in VALID_LANGUAGES else "auto"

        catalog = self.tts_catalog.get_catalog_payload()
        default_provider = catalog.get("default_provider", "piper")
        provider_info = catalog.get("providers", {})
        default_voices = provider_info.get(default_provider, {}).get("voices") or []
        fallback_voice_a = default_voices[0]["id"] if default_voices else ""
        fallback_voice_b = default_voices[1]["id"] if len(default_voices) > 1 else fallback_voice_a

        cfg_a = _normalize_host_config(
            host_a or {},
            default_name="Лира",
            default_role="объясняет",
            default_provider=default_provider,
            default_voice=fallback_voice_a,
        )
        cfg_b = _normalize_host_config(
            host_b or {},
            default_name="Патрик",
            default_role="спрашивает",
            default_provider=default_provider,
            default_voice=fallback_voice_b,
        )

        # Verify both hosts' providers and voices are available right now.
        for host_cfg in (cfg_a, cfg_b):
            provider = self.tts_catalog.get_provider(host_cfg.provider)
            ok, reason = provider.is_available()
            if not ok:
                raise ValueError(reason)
            valid_ids = {v["id"] for v in provider.list_voices()}
            if host_cfg.voice not in valid_ids:
                raise ValueError(
                    f"Голос '{host_cfg.voice}' не найден в движке '{host_cfg.provider}'."
                )

        return norm_duration, norm_style, norm_lang, cfg_a, cfg_b

    def run(
        self,
        *,
        topic: str,
        upload_ids: list[str] | None = None,
        duration_preset: str = "10m",
        style: str = "simple",
        language: str = "auto",
        host_a: dict[str, Any] | None = None,
        host_b: dict[str, Any] | None = None,
        fact_check: bool = True,
    ) -> dict[str, Any]:
        """Run the full podcast generation workflow synchronously (invoke via asyncio.to_thread)."""
        uploads = list(upload_ids or [])
        norm_duration, norm_style, norm_lang, cfg_a, cfg_b = self.validate_request(
            topic=topic,
            upload_ids=uploads,
            duration_preset=duration_preset,
            style=style,
            language=language,
            host_a=host_a or {},
            host_b=host_b or {},
        )

        with self._run_lock:
            if self._running_podcast_id is not None:
                raise RuntimeError("Другой выпуск подкаста уже генерируется.")
            self._cancel_event.clear()
            initial_title = (topic or "").strip().splitlines()[0][:80] if (topic or "").strip() else "Новый выпуск"
            podcast = self.store.create_podcast(
                title=initial_title,
                topic=(topic or "").strip(),
                duration_preset=norm_duration,
                style=norm_style,
                language=norm_lang,
                host_a=cfg_a.to_dict(),
                host_b=cfg_b.to_dict(),
            )
            podcast_id = podcast["id"]
            self._running_podcast_id = podcast_id

        self._emit({"type": "podcast_started", "podcast": podcast})
        work_dir = self.store.episode_dir(podcast_id) / "_work"

        try:
            # Stage 1: Source Ingestion
            self._set_stage(podcast_id, "ingesting", "Разбираем файлы, ссылки и тему...", 0.06)
            sources = self._ingest_sources(topic=topic, upload_ids=uploads)
            source_bundle, source_summary = build_bounded_source_bundle(sources)
            if sources:
                self.store.save_sources(podcast_id, [s.to_metadata() for s in sources])
                self.store.update_podcast(podcast_id, source_summary=source_summary)

            effective_lang = detect_language(norm_lang, f"{topic}\n{source_bundle[:3000]}")
            model = self._default_model_getter()

            # Stage 2: Outline & Cut Notes
            self._set_stage(podcast_id, "planning", "Составляем структуру выпуска, вопросы и примеры...", 0.16)
            plan = self._generate_plan(
                model=model,
                topic=topic,
                source_bundle=source_bundle,
                duration_preset=norm_duration,
                style=norm_style,
                lang=effective_lang,
                host_a=cfg_a,
                host_b=cfg_b,
            )
            episode_title = str(plan.get("title") or initial_title).strip()[:160] or initial_title
            omitted_notes = [
                str(item).strip()
                for item in (plan.get("omitted_notes") or [])
                if str(item).strip()
            ][:8]
            self.store.update_podcast(
                podcast_id,
                title=episode_title,
                omitted_notes=omitted_notes,
            )

            # Stage 3: Dialogue Scripting
            self._set_stage(podcast_id, "scripting", "Пишем живой диалог ведущих...", 0.30)
            turns = self._generate_dialogue(
                model=model,
                topic=topic,
                source_bundle=source_bundle,
                plan=plan,
                duration_preset=norm_duration,
                style=norm_style,
                lang=effective_lang,
                host_a=cfg_a,
                host_b=cfg_b,
            )
            if not turns:
                raise RuntimeError("Не удалось сгенерировать реплики для подкаста.")

            # Stage 4: Optional Fact-check against sources
            corrections_count = 0
            if fact_check and source_bundle:
                self._set_stage(podcast_id, "fact_checking", "Сверяем факты с исходным материалом...", 0.45)
                turns, corrections_count = self._fact_check_turns(
                    model=model,
                    source_bundle=source_bundle,
                    turns=turns,
                    lang=effective_lang,
                )
                self.store.update_podcast(podcast_id, corrections_count=corrections_count)

            # Persist draft turns before TTS so transcript is visible even early.
            self.store.replace_turns(podcast_id, turns)

            # Stage 5: Multi-Speaker TTS Synthesis
            total_turns = len(turns)
            self._set_stage(
                podcast_id,
                "synthesizing",
                f"Озвучиваем выпуск: 0 из {total_turns} реплик...",
                0.50,
            )
            wav_by_index = self._synthesize_all_turns(
                podcast_id=podcast_id,
                turns=turns,
                host_a=cfg_a,
                host_b=cfg_b,
                lang=effective_lang,
                work_dir=work_dir,
            )

            # Stage 6: Mastering & MP3 Export
            self._check_cancelled()
            self._set_stage(podcast_id, "mastering", "Сводим звук и собираем финальный MP3...", 0.93)
            out_mp3 = self.store.episode_dir(podcast_id) / "episode.mp3"
            total_duration_s, timed_turns = master_podcast_turns(
                turns=turns,
                wav_by_index=wav_by_index,
                out_mp3=out_mp3,
            )

            self.store.replace_turns(podcast_id, timed_turns)
            transcript_path = self.store.episode_dir(podcast_id) / "transcript.json"
            transcript_path.write_text(
                json.dumps(
                    {
                        "id": podcast_id,
                        "title": episode_title,
                        "duration_s": total_duration_s,
                        "corrections_count": corrections_count,
                        "omitted_notes": omitted_notes,
                        "turns": timed_turns,
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )

            completed = self.store.update_podcast(
                podcast_id,
                status="completed",
                stage="completed",
                stage_detail="Готово",
                error=None,
                audio_path=str(out_mp3),
                duration_s=total_duration_s,
                corrections_count=corrections_count,
                omitted_notes=omitted_notes,
            )
            assert completed is not None
            self._emit({"type": "podcast_done", "podcast": completed})
            return completed

        except (PodcastCancelledError, TTSCancelledError) as exc:
            cancelled = self.store.update_podcast(
                podcast_id,
                status="cancelled",
                stage="cancelled",
                stage_detail="Отменено",
                error=str(exc),
            )
            if cancelled is not None:
                self._emit({"type": "podcast_done", "podcast": cancelled})
            raise PodcastCancelledError(str(exc)) from exc
        except Exception as exc:
            log.exception("Podcast generation failed for %s", podcast_id)
            failed = self.store.update_podcast(
                podcast_id,
                status="error",
                stage="error",
                stage_detail="Ошибка",
                error=str(exc),
            )
            self._emit(
                {
                    "type": "podcast_error",
                    "podcast_id": podcast_id,
                    "error": str(exc),
                    "podcast": failed,
                }
            )
            raise
        finally:
            if work_dir.is_dir():
                try:
                    shutil.rmtree(work_dir)
                except OSError:
                    log.debug("Could not remove temp work_dir %s", work_dir, exc_info=True)
            with self._run_lock:
                self._running_podcast_id = None

    def _ingest_sources(self, *, topic: str, upload_ids: list[str]) -> list[ExtractedSource]:
        self._check_cancelled()
        sources: list[ExtractedSource] = []
        if upload_ids:
            sources.extend(self.upload_staging.load_uploads(upload_ids))

        for url in extract_urls_from_text(topic)[:5]:
            self._check_cancelled()
            yt_id = extract_youtube_video_id(url)
            if yt_id:
                sources.append(fetch_youtube_source(url, yt_id))
            else:
                sources.append(fetch_webpage_source(url))
        return sources

    def _generate_plan(
        self,
        *,
        model: str,
        topic: str,
        source_bundle: str,
        duration_preset: str,
        style: str,
        lang: str,
        host_a: HostVoiceConfig,
        host_b: HostVoiceConfig,
    ) -> dict[str, Any]:
        dur = DURATION_CONFIG[duration_preset]
        style_desc = STYLE_INSTRUCTIONS[style][lang]
        lang_label = "Russian" if lang == "ru" else "English"

        system_prompt = (
            f"You are an executive podcast producer creating a two-host podcast plan in {lang_label}.\n"
            f"Hosts:\n"
            f"- Host A: {host_a.name} ({host_a.role})\n"
            f"- Host B: {host_b.name} ({host_b.role})\n"
            f"{style_desc}\n\n"
            "Return STRICT JSON with schema:\n"
            "{\n"
            '  "title": "Compelling concise episode title",\n'
            '  "hook": "1-2 sentence opening hook question or surprising insight",\n'
            '  "sections": [\n'
            '    {"title": "Section topic", "questions": ["..."], "examples": ["..."], "key_points": ["..."]}\n'
            "  ],\n"
            '  "takeaways": ["Clear practical conclusion 1", "..."],\n'
            '  "omitted_notes": ["Important nuance or subtopic left out to keep pacing tight", "..."]\n'
            "}\n"
            f"Design exactly {dur['sections']} sections. Write all text values in {lang_label}."
        )
        user_parts = [f"User request / topic:\n{topic or '(see attached sources)'}"]
        if source_bundle:
            user_parts.append(f"Source material:\n{source_bundle}")
        return self._call_json_llm(
            model=model,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": "\n\n".join(user_parts)},
            ],
            max_tokens=2200,
            temperature=0.5,
        )

    def _generate_dialogue(
        self,
        *,
        model: str,
        topic: str,
        source_bundle: str,
        plan: dict[str, Any],
        duration_preset: str,
        style: str,
        lang: str,
        host_a: HostVoiceConfig,
        host_b: HostVoiceConfig,
    ) -> list[dict[str, Any]]:
        dur = DURATION_CONFIG[duration_preset]
        passes = int(dur["passes"])
        sections = list(plan.get("sections") or [])

        if passes == 1 or len(sections) < 2:
            raw_turns = self._generate_dialogue_chunk(
                model=model,
                topic=topic,
                source_bundle=source_bundle,
                plan=plan,
                sections_subset=sections,
                min_turns=int(dur["min_turns"]),
                max_turns=int(dur["max_turns"]),
                target_words=int(dur["target_words"]),
                style=style,
                lang=lang,
                host_a=host_a,
                host_b=host_b,
                part_hint="complete",
                previous_tail=[],
            )
            return self._clean_turns(raw_turns, host_a, host_b)

        mid = len(sections) // 2
        part1_raw = self._generate_dialogue_chunk(
            model=model,
            topic=topic,
            source_bundle=source_bundle,
            plan=plan,
            sections_subset=sections[:mid],
            min_turns=int(dur["min_turns"] // 2),
            max_turns=int(dur["max_turns"] // 2),
            target_words=int(dur["target_words"] // 2),
            style=style,
            lang=lang,
            host_a=host_a,
            host_b=host_b,
            part_hint="part1",
            previous_tail=[],
        )
        part1 = self._clean_turns(part1_raw, host_a, host_b)
        part2_raw = self._generate_dialogue_chunk(
            model=model,
            topic=topic,
            source_bundle=source_bundle,
            plan=plan,
            sections_subset=sections[mid:],
            min_turns=int(dur["min_turns"] // 2),
            max_turns=int(dur["max_turns"] // 2),
            target_words=int(dur["target_words"] // 2),
            style=style,
            lang=lang,
            host_a=host_a,
            host_b=host_b,
            part_hint="part2",
            previous_tail=part1[-4:],
        )
        part2 = self._clean_turns(part2_raw, host_a, host_b)
        combined = part1 + part2
        for idx, item in enumerate(combined):
            item["index"] = idx
        return combined

    def _generate_dialogue_chunk(
        self,
        *,
        model: str,
        topic: str,
        source_bundle: str,
        plan: dict[str, Any],
        sections_subset: list[Any],
        min_turns: int,
        max_turns: int,
        target_words: int,
        style: str,
        lang: str,
        host_a: HostVoiceConfig,
        host_b: HostVoiceConfig,
        part_hint: str,
        previous_tail: list[dict[str, Any]],
    ) -> list[Any]:
        style_desc = STYLE_INSTRUCTIONS[style][lang]
        lang_label = "Russian" if lang == "ru" else "English"
        phonetic_rule = (
            "- Field 'say' is read aloud by Russian TTS: spell Latin acronyms phonetically "
            "(e.g. 'API' -> 'эй-пи-ай', 'AI' -> 'и-и', 'SQL' -> 'эс-кью-эль', 'SaaS' -> 'саас'), "
            "avoid raw symbols/URLs/markdown, and keep punctuation natural for breathing pauses.\n"
            if lang == "ru"
            else "- Field 'say' is read aloud by English TTS: avoid markdown, raw URLs, or awkward symbols.\n"
        )
        part_rule = {
            "complete": "Write the full episode from opening hook through concrete examples to final takeaways.",
            "part1": "Write Part 1: opening hook + cover the assigned first-half sections. End naturally leading into Part 2 (no final sign-off yet).",
            "part2": "Continue seamlessly from the previous turns, cover the remaining sections, and wrap up with strong takeaways and closing.",
        }[part_hint]

        system_prompt = (
            f"You are an expert podcast scriptwriter writing a natural, engaging two-host podcast in {lang_label}.\n"
            f"Hosts:\n"
            f'- speaker "a": {host_a.name} ({host_a.role})\n'
            f'- speaker "b": {host_b.name} ({host_b.role})\n'
            f"{style_desc}\n"
            f"{part_rule}\n\n"
            "Dialogue quality rules:\n"
            "- Sound like two real smart people talking aloud: short reactive turns mixed with richer explanations, natural follow-up questions, concrete examples, and clear takeaways.\n"
            "- Never repeat robotic filler ('Отличный вопрос!', 'Давай разберем это подробнее') every turn.\n"
            "- Never use stage directions like [laughs] or *pauses*.\n"
            f"- Aim for {min_turns} to {max_turns} turns (~{target_words} words total).\n"
            f"{phonetic_rule}\n"
            "Return STRICT JSON with schema:\n"
            '{"turns": [{"speaker": "a" | "b", "text": "Display transcript line", "say": "TTS spoken line"}]}'
        )

        user_chunks = [
            f"Episode title: {plan.get('title', '')}",
            f"Hook: {plan.get('hook', '')}",
            f"Sections to cover:\n{json.dumps(sections_subset, ensure_ascii=False, indent=2)}",
            f"Planned takeaways:\n{json.dumps(plan.get('takeaways') or [], ensure_ascii=False)}",
            f"Original user topic/instructions:\n{topic or '(based on sources)'}",
        ]
        if previous_tail:
            tail_text = "\n".join(f"{t['speaker_name']}: {t['text']}" for t in previous_tail)
            user_chunks.append(f"Last turns from Part 1 (continue directly after these):\n{tail_text}")
        if source_bundle:
            user_chunks.append(f"Grounded source material:\n{source_bundle[:26000]}")

        result = self._call_json_llm(
            model=model,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": "\n\n".join(user_chunks)},
            ],
            max_tokens=6000,
            temperature=DEFAULT_PODCAST_TEMPERATURE,
        )
        raw_turns = result.get("turns")
        if not isinstance(raw_turns, list):
            raise ValueError("Ответ модели не содержит список реплик 'turns'.")
        return raw_turns

    def _clean_turns(
        self,
        raw_turns: list[Any],
        host_a: HostVoiceConfig,
        host_b: HostVoiceConfig,
    ) -> list[dict[str, Any]]:
        cleaned: list[dict[str, Any]] = []
        for item in raw_turns:
            if not isinstance(item, dict):
                continue
            raw_speaker = str(item.get("speaker") or "").strip().lower()
            if raw_speaker in {"b", "host_b", "2", host_b.name.lower()}:
                speaker = "b"
                speaker_name = host_b.name
            else:
                speaker = "a"
                speaker_name = host_a.name

            text = str(item.get("text") or "").strip()
            say = sanitize_spoken_text(str(item.get("say") or text))
            if not text and say:
                text = say
            if not say:
                continue
            cleaned.append(
                {
                    "index": len(cleaned),
                    "speaker": speaker,
                    "speaker_name": speaker_name,
                    "text": text,
                    "say": say,
                    "start_s": 0.0,
                    "end_s": 0.0,
                }
            )
        return cleaned

    def _fact_check_turns(
        self,
        *,
        model: str,
        source_bundle: str,
        turns: list[dict[str, Any]],
        lang: str,
    ) -> tuple[list[dict[str, Any]], int]:
        lang_label = "Russian" if lang == "ru" else "English"
        compact_turns = [
            {"index": t["index"], "speaker": t["speaker_name"], "text": t["text"]}
            for t in turns
        ]
        system_prompt = (
            f"You are a strict fact-checker verifying a podcast script in {lang_label} against source material.\n"
            "Find ONLY genuine factual errors, wrong numbers, misattributed claims, or unsupported inventions.\n"
            "Do NOT rewrite lines for style if they are factually consistent.\n"
            "Return STRICT JSON:\n"
            '{"corrections": [{"index": 0, "text": "Corrected display text", "say": "Corrected TTS text"}]}\n'
            'If everything is accurate, return {"corrections": []}.'
        )
        user_prompt = (
            f"Source material:\n{source_bundle[:24000]}\n\n"
            f"Script turns:\n{json.dumps(compact_turns, ensure_ascii=False)}"
        )
        try:
            res = self._call_json_llm(
                model=model,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                max_tokens=2400,
                temperature=0.1,
            )
        except Exception:
            log.warning("Fact-check pass failed; proceeding with original script", exc_info=True)
            return turns, 0

        corrections = res.get("corrections")
        if not isinstance(corrections, list) or not corrections:
            return turns, 0

        updated = [dict(t) for t in turns]
        applied = 0
        for item in corrections:
            if not isinstance(item, dict):
                continue
            try:
                idx = int(item.get("index"))
            except (TypeError, ValueError):
                continue
            if not (0 <= idx < len(updated)):
                continue
            new_text = str(item.get("text") or "").strip()
            new_say = sanitize_spoken_text(str(item.get("say") or new_text))
            if not new_text or not new_say:
                continue
            if new_text != updated[idx]["text"]:
                updated[idx]["text"] = new_text
                updated[idx]["say"] = new_say
                applied += 1
        return updated, applied

    def _synthesize_all_turns(
        self,
        *,
        podcast_id: str,
        turns: list[dict[str, Any]],
        host_a: HostVoiceConfig,
        host_b: HostVoiceConfig,
        lang: str,
        work_dir: Path,
    ) -> dict[int, Path]:
        tasks_by_provider: dict[str, list[TurnSynthTask]] = {}
        for idx, turn in enumerate(turns):
            cfg = host_b if turn["speaker"] == "b" else host_a
            task = TurnSynthTask(
                index=idx,
                speaker=str(turn["speaker"]),
                speaker_name=str(turn["speaker_name"]),
                text=str(turn["text"]),
                say=str(turn["say"]),
                provider=cfg.provider,
                voice=cfg.voice,
                speed=cfg.speed,
                lang=lang,
            )
            tasks_by_provider.setdefault(cfg.provider, []).append(task)

        total_turns = len(turns)
        completed_count = 0
        count_lock = threading.Lock()
        wav_by_index: dict[int, Path] = {}

        def _on_turn_done(_turn_index: int) -> None:
            nonlocal completed_count
            with count_lock:
                completed_count += 1
                done_now = completed_count
            progress = 0.50 + (0.40 * (done_now / max(1, total_turns)))
            self._set_stage(
                podcast_id,
                "synthesizing",
                f"Озвучиваем выпуск: {done_now} из {total_turns} реплик...",
                progress,
            )

        # Run Piper before so fast local synthesis streams progress immediately.
        ordered_providers = sorted(tasks_by_provider.keys(), key=lambda p: (0 if p == "piper" else 1, p))
        for provider_name in ordered_providers:
            self._check_cancelled()
            provider = self.tts_catalog.get_provider(provider_name)
            provider_wavs = provider.synthesize_turns(
                tasks_by_provider[provider_name],
                work_dir / provider_name,
                on_turn_done=_on_turn_done,
                cancel_event=self._cancel_event,
            )
            wav_by_index.update(provider_wavs)

        return wav_by_index
