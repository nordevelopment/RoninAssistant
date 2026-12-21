"""Piper TTS provider: models and worker live in `piper_tts/`, runtime is the app interpreter."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import time
from typing import Any, Callable

import config
from core.tts.base import TTSCancelledError, TTSError, TurnSynthTask

PIPER_VOICE_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,79}$")
RUNTIME_PROBE_TIMEOUT_S = 30.0
# find_spec only resolves modules, so the probe stays fast and never loads onnxruntime.
RUNTIME_PROBE_CODE = (
    "import importlib.util as u, sys; "
    "ok = (u.find_spec('piper_tts') or u.find_spec('piper')) and u.find_spec('onnxruntime'); "
    "sys.exit(0 if ok else 3)"
)

PIPER_VOICE_META: dict[str, tuple[str, str]] = {
    "ru_RU-irina-medium": ("female", "RU · женский"),
    "ru_RU-ruslan-medium": ("male", "RU · мужской (молодой)"),
    "ru_RU-denis-medium": ("male", "RU · мужской"),
    "ru_RU-dmitri-medium": ("male", "RU · мужской"),
    "en_US-lessac-medium": ("female", "EN · female"),
    "en_US-ryan-medium": ("male", "EN · male"),
    "hy_AM-gor-medium": ("male", "HY · армянский мужской"),
}


class PiperTTSProvider:
    """Multi-speaker Piper ONNX provider; synthesis runs in a worker subprocess."""

    name = "piper"

    def __init__(
        self,
        *,
        python_exe: Path | None = None,
        models_dir: Path | None = None,
        worker_script: Path | None = None,
    ) -> None:
        self.python_exe = Path(python_exe) if python_exe is not None else config.PIPER_PYTHON
        self.models_dir = Path(models_dir) if models_dir is not None else config.PIPER_MODELS_DIR
        self.worker_script = Path(worker_script) if worker_script is not None else config.PIPER_WORKER_SCRIPT
        self._probe_lock = threading.Lock()
        self._probe_cache: tuple[tuple[str, int], tuple[bool, str]] | None = None

    def _runtime_fingerprint(self) -> tuple[str, int]:
        # site-packages mtime changes on pip install/uninstall, which invalidates the cached probe.
        # Venv layout is <venv>/Scripts/python.exe, a base install is <prefix>/python.exe.
        candidates = (
            self.python_exe.parent.parent / "Lib" / "site-packages",
            self.python_exe.parent / "Lib" / "site-packages",
        )
        stamp_source = next((p for p in candidates if p.is_dir()), self.python_exe)
        return str(self.python_exe), stamp_source.stat().st_mtime_ns

    def _probe_runtime(self) -> tuple[bool, str]:
        """Verify the interpreter can import Piper; file existence alone accepts an empty venv."""
        fingerprint = self._runtime_fingerprint()
        with self._probe_lock:
            if self._probe_cache is not None and self._probe_cache[0] == fingerprint:
                return self._probe_cache[1]
            try:
                # -I drops cwd from sys.path: the repo's `piper_tts/` folder would otherwise
                # satisfy find_spec('piper_tts') as a namespace package.
                run_kwargs: dict[str, Any] = {}
                if sys.platform == "win32":
                    run_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                completed = subprocess.run(
                    [str(self.python_exe), "-I", "-c", RUNTIME_PROBE_CODE],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=RUNTIME_PROBE_TIMEOUT_S,
                    check=False,
                    **run_kwargs,
                )
            except subprocess.TimeoutExpired:
                result = (False, f"Piper Python не ответил за {RUNTIME_PROBE_TIMEOUT_S:.0f} с: {self.python_exe}")
            except OSError as exc:
                result = (False, f"Не удалось запустить Piper Python {self.python_exe}: {exc}")
            else:
                if completed.returncode == 0:
                    result = (True, "")
                elif completed.returncode == 3:
                    result = (
                        False,
                        f"В {self.python_exe} не установлены piper-tts/onnxruntime. "
                        "Установите: pip install piper-tts onnxruntime",
                    )
                else:
                    detail = (completed.stderr or completed.stdout).strip()[-300:]
                    result = (False, f"Piper Python завершился с кодом {completed.returncode}: {detail}")
            self._probe_cache = (fingerprint, result)
            return result

    def is_available(self) -> tuple[bool, str]:
        if not self.python_exe.is_file():
            return False, f"Piper Python не найден: {self.python_exe}"
        if not self.worker_script.is_file():
            return False, f"Piper worker скрипт не найден: {self.worker_script}"
        if not self.models_dir.is_dir():
            return False, f"Папка моделей Piper не найдена: {self.models_dir}"
        if not self.list_voices():
            return False, f"В папке {self.models_dir} нет .onnx моделей Piper."
        return self._probe_runtime()

    def list_voices(self) -> list[dict[str, Any]]:
        if not self.models_dir.is_dir():
            return []
        stems = [
            p.stem
            for p in self.models_dir.iterdir()
            if p.is_file() and p.suffix.lower() == ".onnx" and PIPER_VOICE_RE.match(p.stem)
        ]

        def _sort_key(stem: str) -> tuple[int, int, str]:
            locale_rank = 0 if stem.lower().startswith("ru_") else (1 if stem.lower().startswith("en_") else 2)
            preferred = 0 if stem == "ru_RU-irina-medium" else (1 if stem == "ru_RU-ruslan-medium" else 2)
            return (locale_rank, preferred, stem.casefold())

        stems.sort(key=_sort_key)
        voices: list[dict[str, Any]] = []
        for stem in stems:
            parts = stem.split("-")
            locale = parts[0].replace("_", "-") if parts else ""
            raw_label = parts[1].capitalize() if len(parts) >= 2 else stem
            quality = parts[2] if len(parts) >= 3 else ""
            gender, hint = PIPER_VOICE_META.get(stem, ("neutral", f"{locale.upper()} · {quality}".strip(" ·")))
            voices.append(
                {
                    "id": stem,
                    "provider": self.name,
                    "label": raw_label,
                    "locale": locale,
                    "gender": gender,
                    "quality": quality,
                    "hint": hint,
                }
            )
        return voices

    def synthesize_turns(
        self,
        tasks: list[TurnSynthTask],
        work_dir: Path,
        *,
        on_turn_done: Callable[[int], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> dict[int, Path]:
        if not tasks:
            return {}
        ok, reason = self.is_available()
        if not ok:
            raise TTSError(reason)

        work_dir.mkdir(parents=True, exist_ok=True)
        out_paths: dict[int, Path] = {}
        job_turns: list[dict[str, Any]] = []

        for task in tasks:
            if not PIPER_VOICE_RE.match(task.voice):
                raise TTSError(f"Некорректный идентификатор голоса Piper: {task.voice!r}")
            wav_path = work_dir / f"turn_{task.index:04d}.wav"
            out_paths[task.index] = wav_path
            job_turns.append(
                {
                    "index": task.index,
                    "voice": task.voice,
                    "speed": float(task.speed),
                    "lang": task.lang,
                    "say": task.say,
                    "out_wav": str(wav_path),
                }
            )

        job_file = work_dir / "piper_job.json"
        job_file.write_text(json.dumps({"turns": job_turns}, ensure_ascii=False, indent=2), encoding="utf-8")

        cmd = [
            str(self.python_exe),
            str(self.worker_script),
            "--job",
            str(job_file),
            "--models-dir",
            str(self.models_dir),
        ]
        _run_worker_subprocess(
            cmd=cmd,
            engine_label="Piper TTS",
            on_turn_done=on_turn_done,
            cancel_event=cancel_event,
        )
        return out_paths


def _run_worker_subprocess(
    *,
    cmd: list[str],
    engine_label: str,
    on_turn_done: Callable[[int], None] | None,
    cancel_event: threading.Event | None,
) -> None:
    """Run a JSON-line streaming TTS worker subprocess with cooperative cancellation."""
    env = {**os.environ, "PYTHONUTF8": "1", "PYTHONUNBUFFERED": "1"}
    popen_kwargs: dict[str, Any] = {}
    if sys.platform == "win32":
        popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        **popen_kwargs,
    )

    stderr_chunks: list[str] = []

    def _drain_stderr() -> None:
        if proc.stderr is None:
            return
        for line in proc.stderr:
            stderr_chunks.append(line)

    stderr_thread = threading.Thread(target=_drain_stderr, daemon=True)
    stderr_thread.start()

    watcher_stop = threading.Event()

    def _watch_cancel() -> None:
        while not watcher_stop.is_set() and proc.poll() is None:
            if cancel_event is not None and cancel_event.is_set():
                try:
                    proc.terminate()
                except OSError:
                    pass
                return
            time.sleep(0.15)

    cancel_thread = threading.Thread(target=_watch_cancel, daemon=True)
    cancel_thread.start()

    try:
        assert proc.stdout is not None
        for raw_line in proc.stdout:
            if cancel_event is not None and cancel_event.is_set():
                raise TTSCancelledError(f"{engine_label}: генерация отменена.")
            line = raw_line.strip()
            if not line:
                continue
            try:
                evt = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(evt, dict) and evt.get("type") == "turn_done" and on_turn_done is not None:
                on_turn_done(int(evt.get("index", 0)))
        returncode = proc.wait()
    finally:
        watcher_stop.set()
        if proc.poll() is None:
            try:
                proc.kill()
            except OSError:
                pass
            proc.wait()
        stderr_thread.join(timeout=2.0)
        cancel_thread.join(timeout=1.0)

    if cancel_event is not None and cancel_event.is_set():
        raise TTSCancelledError(f"{engine_label}: генерация отменена.")
    if returncode != 0:
        detail = "".join(stderr_chunks).strip()[-500:]
        raise TTSError(f"{engine_label} завершился с ошибкой (код {returncode}): {detail or 'без подробностей'}")
