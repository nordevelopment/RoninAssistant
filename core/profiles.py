"""Filesystem-backed repository for agent system prompt profiles (agents/<name>/AGENT.md)."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import tempfile
from typing import Any

import config

AGENT_NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,39}$")
MAX_DISPLAY_NAME_LENGTH = 60
PROFILE_META_FILENAME = "profile.json"


def is_valid_agent_name(name: str) -> bool:
    return bool(AGENT_NAME_RE.match(name))


def normalize_display_name(display_name: str | None) -> str:
    """Validate and normalize an agent's human-readable display name."""
    if display_name is None:
        return ""
    if "\r" in display_name or "\n" in display_name:
        raise ValueError("Agent name must be a single line")
    cleaned = display_name.strip()
    if len(cleaned) > MAX_DISPLAY_NAME_LENGTH:
        raise ValueError(f"Agent name must be at most {MAX_DISPLAY_NAME_LENGTH} characters")
    return cleaned


class AgentProfileStore:
    """Manages agent system prompts stored under <agents_dir>/<name>/AGENT.md."""

    def __init__(self, agents_dir: Path | None = None) -> None:
        self._agents_dir = Path(agents_dir) if agents_dir is not None else None

    @property
    def agents_dir(self) -> Path:
        if self._agents_dir is not None:
            return self._agents_dir
        return config.AGENTS_DIR

    def _resolve_profile_dir(self, name: str) -> Path:
        if not is_valid_agent_name(name):
            raise ValueError(f"Invalid agent name: {name!r}")
        root = self.agents_dir.resolve()
        target_dir = (self.agents_dir / name).resolve()
        if target_dir.parent != root:
            raise ValueError("Invalid agent path")
        return target_dir

    def _read_display_name(self, agent_dir: Path, fallback: str) -> str:
        meta_file = agent_dir / PROFILE_META_FILENAME
        if not meta_file.is_file():
            return fallback
        try:
            raw = json.loads(meta_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return fallback
        if not isinstance(raw, dict):
            return fallback
        value = raw.get("display_name")
        if not isinstance(value, str):
            return fallback
        try:
            cleaned = normalize_display_name(value)
        except ValueError:
            return fallback
        return cleaned or fallback

    def _write_display_name(self, agent_dir: Path, agent_id: str, display_name: str) -> None:
        meta_file = agent_dir / PROFILE_META_FILENAME
        if not display_name or display_name == agent_id:
            meta_file.unlink(missing_ok=True)
            return
        payload = json.dumps({"display_name": display_name}, ensure_ascii=False, indent=2) + "\n"
        fd, tmp_name = tempfile.mkstemp(
            dir=str(agent_dir),
            prefix=".profile.",
            suffix=".tmp",
        )
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(payload)
            os.replace(tmp_path, meta_file)
        except BaseException:
            tmp_path.unlink(missing_ok=True)
            raise

    def get_display_name(self, agent_name: str) -> str:
        """Return the human-readable display name for agent_name, falling back to agent_name."""
        if not is_valid_agent_name(agent_name):
            return agent_name
        return self._read_display_name(self.agents_dir / agent_name, fallback=agent_name)

    def read_prompt(self, agent_name: str) -> str:
        """Read the prompt for agent_name, falling back to DEFAULT_SYSTEM_PROMPT."""
        if is_valid_agent_name(agent_name):
            filepath = self.agents_dir / agent_name / "AGENT.md"
            if filepath.is_file():
                try:
                    content = filepath.read_text(encoding="utf-8").strip()
                    if content:
                        return content
                except OSError:
                    pass
        return config.DEFAULT_SYSTEM_PROMPT.strip()

    def list_profiles(self, active_name: str = "main") -> list[dict[str, Any]]:
        """List all valid agent profiles, always placing 'main' first."""
        agents_by_name: dict[str, dict[str, Any]] = {}
        root = self.agents_dir
        if root.is_dir():
            for entry in sorted(root.iterdir(), key=lambda p: p.name.lower()):
                if not entry.is_dir() or not is_valid_agent_name(entry.name):
                    continue
                prompt_file = entry / "AGENT.md"
                if not prompt_file.is_file():
                    continue
                try:
                    prompt_text = prompt_file.read_text(encoding="utf-8").strip()
                except OSError:
                    continue
                agents_by_name[entry.name] = {
                    "name": entry.name,
                    "display_name": self._read_display_name(entry, fallback=entry.name),
                    "prompt": prompt_text,
                    "is_default": entry.name == "main",
                    "is_active": entry.name == active_name,
                }

        if "main" not in agents_by_name:
            agents_by_name["main"] = {
                "name": "main",
                "display_name": self._read_display_name(root / "main", fallback="main"),
                "prompt": config.DEFAULT_SYSTEM_PROMPT.strip(),
                "is_default": True,
                "is_active": active_name == "main",
            }

        ordered = [agents_by_name["main"]]
        for name in sorted(k for k in agents_by_name if k != "main"):
            ordered.append(agents_by_name[name])
        return ordered

    def exists(self, name: str) -> bool:
        if not is_valid_agent_name(name):
            return False
        return name in {item["name"] for item in self.list_profiles(active_name=name)}

    def save_profile(
        self,
        name: str,
        prompt: str,
        display_name: str | None = None,
    ) -> Path:
        """Validate and persist an agent's AGENT.md file and optional profile.json metadata."""
        clean_name = name.strip()
        clean_prompt = prompt.strip()
        if not is_valid_agent_name(clean_name):
            raise ValueError("Имя агента должно содержать 1–40 латинских букв, цифр, '-' или '_'")
        if not clean_prompt:
            raise ValueError("Системная инструкция агента не может быть пустой")
        clean_display_name: str | None = (
            normalize_display_name(display_name) if display_name is not None else None
        )

        target_dir = self._resolve_profile_dir(clean_name)
        target_dir.mkdir(parents=True, exist_ok=True)
        prompt_file = target_dir / "AGENT.md"
        prompt_file.write_text(clean_prompt + "\n", encoding="utf-8")
        if clean_display_name is not None:
            self._write_display_name(target_dir, clean_name, clean_display_name)
        return prompt_file

    def delete_profile(self, name: str) -> None:
        """Delete a non-default agent profile and remove its directory if empty."""
        clean_name = name.strip()
        if not is_valid_agent_name(clean_name) or clean_name == "main":
            raise ValueError("Нельзя удалить базового агента main")

        target_dir = self._resolve_profile_dir(clean_name)
        prompt_file = target_dir / "AGENT.md"
        if not prompt_file.is_file():
            raise FileNotFoundError(f"Unknown agent: {clean_name!r}")

        prompt_file.unlink()
        (target_dir / PROFILE_META_FILENAME).unlink(missing_ok=True)
        try:
            target_dir.rmdir()
        except OSError:
            pass
