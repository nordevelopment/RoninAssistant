"""Shared contracts and data models for multi-speaker podcast TTS providers."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import threading
from typing import Any, Callable, Protocol

VALID_TTS_PROVIDERS = frozenset({"piper"})


class TTSError(RuntimeError):
    """Raised when TTS synthesis or audio mastering fails."""


class TTSCancelledError(TTSError):
    """Raised when an active TTS synthesis job is cancelled."""


@dataclass(frozen=True)
class HostVoiceConfig:
    name: str
    role: str
    provider: str  # "piper"
    voice: str
    speed: float = 1.05

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "role": self.role,
            "provider": self.provider,
            "voice": self.voice,
            "speed": self.speed,
        }


@dataclass(frozen=True)
class TurnSynthTask:
    index: int
    speaker: str  # "a" | "b"
    speaker_name: str
    text: str
    say: str
    provider: str
    voice: str
    speed: float
    lang: str = "ru"


ProgressCallback = Callable[[int, int], None]


class TTSProvider(Protocol):
    """Unified interface for local and future online TTS providers."""

    name: str

    def is_available(self) -> tuple[bool, str]:
        """Return (available, human_readable_reason_if_unavailable)."""
        ...

    def list_voices(self) -> list[dict[str, Any]]:
        """Return available voice descriptors for UI selection."""
        ...

    def synthesize_turns(
        self,
        tasks: list[TurnSynthTask],
        work_dir: Path,
        *,
        on_turn_done: Callable[[int], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> dict[int, Path]:
        """Synthesize assigned turns and return a mapping of turn_index -> WAV path."""
        ...
