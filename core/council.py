"""Three-stage AI Council orchestration engine: Opinions -> Debate -> Summary."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import logging
import threading
from time import perf_counter
from typing import Any, Callable

from core.agent import EventCallback, _to_plain
from core.council_store import CouncilStore

log = logging.getLogger("pyaiagent.council")

MIN_COUNCIL_PARTICIPANTS = 2
MAX_COUNCIL_PARTICIPANTS = 6
DEFAULT_COUNCIL_TEMPERATURE = 0.7


class CouncilCancelledError(Exception):
    """Raised when an active AI Council run is cancelled."""


def build_opinion_messages(persona: dict[str, Any], question: str) -> list[dict[str, str]]:
    """Build Stage 1 (independent opinion) messages for a single participant."""
    system_prompt = (
        f"Ты — {persona['name']} ({persona['role']}), участник Совета ИИ.\n"
        f"Твой характер и позиция:\n{persona['prompt']}\n\n"
        "Правила этапа «Мнения»:\n"
        "- Отвечай на вопрос пользователя строго от первого лица и в рамках своей роли.\n"
        "- Ты отвечаешь независимо и ещё не видел ответы других участников.\n"
        "- Будь конкретным, содержательным и честным; избегай общих фраз и воды.\n"
        "- Отвечай на языке вопроса пользователя (1–3 плотных абзаца или короткий список)."
    )
    user_prompt = f"Вопрос для совета:\n{question}"
    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]


def build_debate_messages(
    persona: dict[str, Any],
    question: str,
    own_opinion: str,
    other_opinions: list[dict[str, Any]],
) -> list[dict[str, str]]:
    """Build Stage 2 (cross-debate) messages with strict self/opponent identity separation."""
    other_names = ", ".join(item["speaker_name"] for item in other_opinions)
    others_block = "\n\n".join(
        f"### {item['speaker_name']} ({item['speaker_role']}):\n{item['content']}"
        for item in other_opinions
    )
    system_prompt = (
        f"Ты — {persona['name']} ({persona['role']}), участник Совета ИИ.\n"
        f"Твой характер и позиция:\n{persona['prompt']}\n\n"
        "Правила этапа «Спор»:\n"
        f"- Твои собеседники в этом совете: {other_names}.\n"
        "- Отвечай строго от первого лица.\n"
        f"- Обращайся по имени ТОЛЬКО к другим участникам ({other_names}). "
        f"НИКОГДА не обращайся к самому себе ({persona['name']}) во втором лице и не спорь с собой.\n"
        "- Укажи, с чем конкретно ты согласен у оппонентов, с чем не согласен и почему.\n"
        "- Не соглашайся из вежливости — защищай свою позицию, если видишь слабые места у других.\n"
        "- Пиши ёмко (1–2 плотных абзаца) на языке вопроса пользователя."
    )
    user_prompt = (
        f"Вопрос для совета:\n{question}\n\n"
        f"Твой собственный предыдущий ответ (ты — {persona['name']}):\n{own_opinion}\n\n"
        f"Ответы других участников:\n{others_block}\n\n"
        "Ответь другим участникам."
    )
    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]


def build_summary_messages(
    moderator: dict[str, Any],
    question: str,
    participants: list[dict[str, Any]],
    opinion_entries: list[dict[str, Any]],
    debate_entries: list[dict[str, Any]],
) -> list[dict[str, str]]:
    """Build Stage 3 (structured verdict) messages for the council moderator."""
    all_names = ", ".join(p["name"] for p in participants)
    opinions_block = "\n\n".join(
        f"### {item['speaker_name']} ({item['speaker_role']}):\n{item['content']}"
        for item in opinion_entries
        if item.get("status") == "completed" and item.get("content")
    )
    debate_block = "\n\n".join(
        f"### {item['speaker_name']} ({item['speaker_role']}):\n{item['content']}"
        for item in debate_entries
        if item.get("status") == "completed" and item.get("content")
    )

    system_prompt = (
        f"Ты — {moderator['name']} ({moderator['role']}), ведущий Совета ИИ.\n"
        f"Подведи честный и структурированный итог обсуждения участников ({all_names}).\n\n"
        "Оформи ответ строго тремя разделами Markdown:\n"
        "### Сошлись\n"
        "Ключевые точки согласия между участниками.\n\n"
        "### Разошлись\n"
        "Главные противоречия, разные приоритеты и риски (с указанием имён участников).\n\n"
        "### Что советуем делать\n"
        "Конкретный практичный план действий (3–5 шагов), синтезирующий лучшие аргументы совета.\n\n"
        "Отвечай на языке вопроса пользователя. Начинай сразу с первого заголовка, без воды."
    )

    parts = [
        f"Вопрос для совета:\n{question}",
        f"Этап 1 — Независимые мнения:\n{opinions_block}",
    ]
    if debate_block:
        parts.append(f"Этап 2 — Спор участников:\n{debate_block}")
    else:
        parts.append("Этап 2 — Спор был пропущен, так как доступен ответ только одного участника.")
    parts.append("Собери итоговый вердикт совета.")

    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": "\n\n".join(parts)},
    ]


class CouncilRunner:
    """Thread-safe 3-stage parallel AI Council runner with live streaming and cancellation."""

    def __init__(
        self,
        *,
        store: CouncilStore,
        client_getter: Callable[[], Any],
        default_model_getter: Callable[[], str],
        default_temperature_getter: Callable[[], float],
        reasoning_level_getter: Callable[[], str],
        on_event: EventCallback | None = None,
        max_workers: int = 4,
    ) -> None:
        self.store = store
        self._client_getter = client_getter
        self._default_model_getter = default_model_getter
        self._default_temperature_getter = default_temperature_getter
        self._reasoning_level_getter = reasoning_level_getter
        self.on_event = on_event
        self.max_workers = max(1, int(max_workers))

        self._run_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._streams_lock = threading.Lock()
        self._cancel_event = threading.Event()
        self._active_streams: set[Any] = set()
        self._running_council_id: str | None = None

    @property
    def is_running(self) -> bool:
        with self._state_lock:
            return self._running_council_id is not None

    @property
    def running_council_id(self) -> str | None:
        with self._state_lock:
            return self._running_council_id

    def _emit(self, event_type: str, **payload: Any) -> None:
        if self.on_event is None:
            return
        try:
            self.on_event({"type": event_type, **payload})
        except Exception:
            log.exception("Council on_event callback failed for event %s", event_type)

    def _clear_running_id(self) -> None:
        with self._state_lock:
            self._running_council_id = None

    def cancel(self) -> bool:
        """Cancel the running council and immediately close all open streaming requests."""
        with self._state_lock:
            if self._running_council_id is None:
                return False
        self._cancel_event.set()
        with self._streams_lock:
            streams = list(self._active_streams)
        for stream in streams:
            if hasattr(stream, "close"):
                try:
                    stream.close()
                except Exception:
                    log.debug("Ignoring error while closing cancelled council stream", exc_info=True)
        return True

    def _check_cancelled(self) -> None:
        if self._cancel_event.is_set():
            raise CouncilCancelledError("Совет остановлен пользователем")

    def _register_stream(self, stream: Any) -> bool:
        with self._streams_lock:
            if self._cancel_event.is_set():
                return False
            self._active_streams.add(stream)
            return True

    def _unregister_stream(self, stream: Any) -> None:
        with self._streams_lock:
            self._active_streams.discard(stream)

    def _effective_temperature(self) -> float:
        try:
            configured = float(self._default_temperature_getter())
        except (TypeError, ValueError):
            return DEFAULT_COUNCIL_TEMPERATURE
        # Coding default (0.2) flattens character voices; lift low values for richer debate.
        if configured < 0.5:
            return DEFAULT_COUNCIL_TEMPERATURE
        return min(configured, 1.2)

    def _create_completion(self, *, model: str, messages: list[dict[str, str]]) -> Any:
        client = self._client_getter()
        kwargs: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "temperature": self._effective_temperature(),
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        reasoning_level = str(self._reasoning_level_getter() or "").strip().lower()
        if reasoning_level:
            if reasoning_level in {"off", "none"}:
                kwargs["extra_body"] = {"reasoning": {"effort": "none"}}
            elif reasoning_level not in {"auto", "default"}:
                kwargs["extra_body"] = {"reasoning": {"effort": reasoning_level}}
        return client.chat.completions.create(**kwargs)

    def _consume_completion(
        self,
        response: Any,
        *,
        council_id: str,
        stage: str,
        speaker_id: str,
    ) -> tuple[str, dict[str, Any]]:
        if hasattr(response, "choices") and not hasattr(response, "__iter__"):
            self._check_cancelled()
            if not response.choices:
                raise RuntimeError("Модель не вернула вариантов ответа")
            data = response.model_dump() if hasattr(response, "model_dump") else {}
            usage = data.get("usage") or {}
            if hasattr(response, "usage") and response.usage:
                usage = response.usage.model_dump() if hasattr(response.usage, "model_dump") else usage
            raw_message = response.choices[0].message
            message = (
                raw_message.model_dump(exclude_none=True)
                if hasattr(raw_message, "model_dump")
                else _to_plain(raw_message)
            )
            content = str(message.get("content") or "").strip()
            if content:
                self._emit(
                    "council_token",
                    council_id=council_id,
                    stage=stage,
                    speaker_id=speaker_id,
                    text=content,
                )
            return content, usage if isinstance(usage, dict) else {}

        if not self._register_stream(response):
            if hasattr(response, "close"):
                response.close()
            raise CouncilCancelledError("Совет остановлен пользователем")

        parts: list[str] = []
        usage: dict[str, Any] = {}
        saw_choice = False
        try:
            for chunk in response:
                self._check_cancelled()
                data = _to_plain(chunk)
                if not isinstance(data, dict):
                    continue

                chunk_usage = data.get("usage")
                if not chunk_usage and hasattr(chunk, "usage") and chunk.usage:
                    chunk_usage = _to_plain(chunk.usage)
                if isinstance(chunk_usage, dict) and chunk_usage:
                    usage = chunk_usage

                choices = data.get("choices") or []
                if not choices:
                    continue
                saw_choice = True
                delta = choices[0].get("delta") or {}
                if not isinstance(delta, dict):
                    continue
                piece = delta.get("content")
                if isinstance(piece, str) and piece:
                    parts.append(piece)
                    self._emit(
                        "council_token",
                        council_id=council_id,
                        stage=stage,
                        speaker_id=speaker_id,
                        text=piece,
                    )
        finally:
            self._unregister_stream(response)
            if hasattr(response, "close"):
                try:
                    response.close()
                except Exception:
                    log.debug("Ignoring error while closing council stream", exc_info=True)

        self._check_cancelled()
        if not saw_choice and not parts:
            raise RuntimeError("Модель вернула пустой ответ")
        return "".join(parts).strip(), usage

    def _run_speaker(
        self,
        *,
        council_id: str,
        stage: str,
        speaker: dict[str, Any],
        seq: int,
        messages: list[dict[str, str]],
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        self._check_cancelled()
        model = str(speaker["effective_model"])
        self._emit(
            "council_entry_start",
            council_id=council_id,
            stage=stage,
            speaker_id=speaker["id"],
            speaker_name=speaker["name"],
            speaker_role=speaker["role"],
            speaker_color=speaker["color"],
            model=model,
            seq=seq,
        )
        try:
            response = self._create_completion(model=model, messages=messages)
            content, usage = self._consume_completion(
                response,
                council_id=council_id,
                stage=stage,
                speaker_id=speaker["id"],
            )
            if not content:
                raise RuntimeError("Модель вернула пустой текст")
            entry = self.store.add_entry(
                council_id=council_id,
                stage=stage,
                speaker_id=speaker["id"],
                speaker_name=speaker["name"],
                speaker_role=speaker["role"],
                speaker_color=speaker["color"],
                model=model,
                content=content,
                status="completed",
                seq=seq,
            )
            self._emit("council_entry_done", council_id=council_id, entry=entry)
            return entry, usage
        except CouncilCancelledError:
            raise
        except Exception as exc:
            if self._cancel_event.is_set():
                raise CouncilCancelledError("Совет остановлен пользователем") from exc
            log.warning(
                "Council %s stage=%s speaker=%s failed: %s",
                council_id,
                stage,
                speaker["id"],
                exc,
            )
            entry = self.store.add_entry(
                council_id=council_id,
                stage=stage,
                speaker_id=speaker["id"],
                speaker_name=speaker["name"],
                speaker_role=speaker["role"],
                speaker_color=speaker["color"],
                model=model,
                content="",
                status="error",
                seq=seq,
                error=str(exc),
            )
            self._emit("council_entry_done", council_id=council_id, entry=entry)
            return entry, {}

    @staticmethod
    def _accumulate_usage(totals: dict[str, Any], usage: dict[str, Any]) -> None:
        if not isinstance(usage, dict):
            return
        totals["prompt_tokens"] += int(usage.get("prompt_tokens") or 0)
        totals["completion_tokens"] += int(usage.get("completion_tokens") or 0)
        cost = usage.get("cost")
        if isinstance(cost, (int, float)):
            totals["cost"] = float(totals["cost"] or 0.0) + float(cost)
            totals["has_cost"] = True

    @staticmethod
    def _finalize_stats(started: float, totals: dict[str, Any]) -> dict[str, Any]:
        prompt_tokens = int(totals["prompt_tokens"])
        completion_tokens = int(totals["completion_tokens"])
        return {
            "elapsed": perf_counter() - started,
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
            "cost": totals["cost"] if totals["has_cost"] else None,
        }

    def prepare_participants(
        self,
        persona_ids: list[str],
        moderator_id: str | None = None,
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        """Validate and snapshot selected personas with effective models resolved."""
        seen: set[str] = set()
        unique_ids: list[str] = []
        for raw_id in persona_ids:
            pid = str(raw_id or "").strip()
            if pid and pid not in seen:
                seen.add(pid)
                unique_ids.append(pid)

        if len(unique_ids) < MIN_COUNCIL_PARTICIPANTS:
            raise ValueError(f"Выберите минимум {MIN_COUNCIL_PARTICIPANTS} участников совета")
        if len(unique_ids) > MAX_COUNCIL_PARTICIPANTS:
            raise ValueError(f"Максимум {MAX_COUNCIL_PARTICIPANTS} участников за столом")

        default_model = str(self._default_model_getter() or "").strip()
        if not default_model:
            raise ValueError("Не настроена модель по умолчанию")

        participants: list[dict[str, Any]] = []
        for pid in unique_ids:
            persona = self.store.get_persona(pid)
            if persona is None:
                raise ValueError(f"Неизвестный персонаж совета: {pid!r}")
            custom_model = str(persona.get("model") or "").strip()
            participants.append(
                {
                    "id": persona["id"],
                    "name": persona["name"],
                    "role": persona["role"],
                    "prompt": persona["prompt"],
                    "color": persona["color"],
                    "model": custom_model,
                    "effective_model": custom_model or default_model,
                }
            )

        mod_id = str(moderator_id or "").strip()
        moderator = next((p for p in participants if p["id"] == mod_id), participants[0])
        return participants, moderator

    def run(
        self,
        *,
        question: str,
        persona_ids: list[str],
        moderator_id: str | None = None,
    ) -> dict[str, Any]:
        """Execute all three stages (Opinions -> Debate -> Summary) synchronously."""
        clean_question = question.strip()
        if not clean_question:
            raise ValueError("Введите вопрос для совета")

        participants, moderator = self.prepare_participants(persona_ids, moderator_id)
        if not self._run_lock.acquire(blocking=False):
            raise RuntimeError("Совет ИИ уже выполняется")

        started = perf_counter()
        totals: dict[str, Any] = {
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "cost": 0.0,
            "has_cost": False,
        }
        council: dict[str, Any] | None = None
        current_stage = "opinion"

        try:
            self._cancel_event.clear()
            snapshot_participants = [
                {
                    "id": p["id"],
                    "name": p["name"],
                    "role": p["role"],
                    "color": p["color"],
                    "model": p["model"],
                    "effective_model": p["effective_model"],
                }
                for p in participants
            ]
            council = self.store.create_council(
                question=clean_question,
                participants=snapshot_participants,
                moderator_id=moderator["id"],
                moderator_name=moderator["name"],
            )
            council_id = council["id"]
            with self._state_lock:
                self._running_council_id = council_id

            self._emit("council_started", council=council)

            # Stage 1: Independent opinions (parallel)
            current_stage = "opinion"
            self.store.update_council_stage(council_id, "opinion")
            self._emit("council_stage", council_id=council_id, stage="opinion")

            opinion_results_by_seq: dict[int, dict[str, Any]] = {}
            worker_count = min(self.max_workers, len(participants))
            with ThreadPoolExecutor(max_workers=worker_count) as pool:
                future_map = {
                    pool.submit(
                        self._run_speaker,
                        council_id=council_id,
                        stage="opinion",
                        speaker=persona,
                        seq=idx,
                        messages=build_opinion_messages(persona, clean_question),
                    ): idx
                    for idx, persona in enumerate(participants)
                }
                for future in as_completed(future_map):
                    idx = future_map[future]
                    entry, usage = future.result()
                    opinion_results_by_seq[idx] = entry
                    self._accumulate_usage(totals, usage)

            self._check_cancelled()
            opinion_entries = [opinion_results_by_seq[i] for i in sorted(opinion_results_by_seq)]
            succeeded_opinions = [e for e in opinion_entries if e["status"] == "completed"]
            if not succeeded_opinions:
                error_msg = "Ни один участник не смог дать ответ на этапе «Мнения»"
                finished = self.store.finish_council(
                    council_id,
                    status="error",
                    current_stage="opinion",
                    stats=self._finalize_stats(started, totals),
                    error=error_msg,
                )
                self._clear_running_id()
                self._emit("council_error", council_id=council_id, error=error_msg)
                self._emit("council_done", council=finished)
                return finished

            # Stage 2: Cross-debate (parallel)
            debate_entries: list[dict[str, Any]] = []
            if len(succeeded_opinions) >= 2:
                current_stage = "debate"
                self.store.update_council_stage(council_id, "debate")
                self._emit("council_stage", council_id=council_id, stage="debate")

                succeeded_ids = {e["speaker_id"] for e in succeeded_opinions}
                opinions_by_speaker = {e["speaker_id"]: e["content"] for e in succeeded_opinions}
                debate_participants = [p for p in participants if p["id"] in succeeded_ids]

                debate_results_by_seq: dict[int, dict[str, Any]] = {}
                with ThreadPoolExecutor(max_workers=min(self.max_workers, len(debate_participants))) as pool:
                    future_map = {}
                    for idx, persona in enumerate(debate_participants):
                        other_opinions = [
                            e for e in succeeded_opinions if e["speaker_id"] != persona["id"]
                        ]
                        msgs = build_debate_messages(
                            persona=persona,
                            question=clean_question,
                            own_opinion=opinions_by_speaker[persona["id"]],
                            other_opinions=other_opinions,
                        )
                        future_map[
                            pool.submit(
                                self._run_speaker,
                                council_id=council_id,
                                stage="debate",
                                speaker=persona,
                                seq=idx,
                                messages=msgs,
                            )
                        ] = idx

                    for future in as_completed(future_map):
                        idx = future_map[future]
                        entry, usage = future.result()
                        debate_results_by_seq[idx] = entry
                        self._accumulate_usage(totals, usage)

                self._check_cancelled()
                debate_entries = [debate_results_by_seq[i] for i in sorted(debate_results_by_seq)]

            # Stage 3: Moderator synthesis
            current_stage = "summary"
            self.store.update_council_stage(council_id, "summary")
            self._emit("council_stage", council_id=council_id, stage="summary")

            summary_messages = build_summary_messages(
                moderator=moderator,
                question=clean_question,
                participants=participants,
                opinion_entries=succeeded_opinions,
                debate_entries=debate_entries,
            )
            summary_entry, summary_usage = self._run_speaker(
                council_id=council_id,
                stage="summary",
                speaker=moderator,
                seq=0,
                messages=summary_messages,
            )
            self._accumulate_usage(totals, summary_usage)
            self._check_cancelled()

            if summary_entry["status"] != "completed":
                error_msg = summary_entry.get("error") or "Не удалось сформировать итог совета"
                finished = self.store.finish_council(
                    council_id,
                    status="error",
                    current_stage="summary",
                    stats=self._finalize_stats(started, totals),
                    error=error_msg,
                )
                self._clear_running_id()
                self._emit("council_error", council_id=council_id, error=error_msg)
                self._emit("council_done", council=finished)
                return finished

            finished = self.store.finish_council(
                council_id,
                status="completed",
                current_stage="done",
                stats=self._finalize_stats(started, totals),
            )
            self._clear_running_id()
            self._emit("council_done", council=finished)
            return finished

        except CouncilCancelledError:
            if council is not None:
                finished = self.store.finish_council(
                    council["id"],
                    status="cancelled",
                    current_stage=current_stage,
                    stats=self._finalize_stats(started, totals),
                    error="Совет остановлен пользователем",
                )
                self._clear_running_id()
                self._emit("council_done", council=finished)
                return finished
            raise
        except Exception as exc:
            log.exception("Council execution failed")
            if council is not None:
                finished = self.store.finish_council(
                    council["id"],
                    status="error",
                    current_stage=current_stage,
                    stats=self._finalize_stats(started, totals),
                    error=str(exc),
                )
                self._clear_running_id()
                self._emit("council_error", council_id=council["id"], error=str(exc))
                self._emit("council_done", council=finished)
                return finished
            raise
        finally:
            self._clear_running_id()
            self._cancel_event.clear()
            self._run_lock.release()
