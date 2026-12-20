"""Filesystem-backed repository for agent system prompt profiles (agents/<name>/AGENT.md)."""

from __future__ import annotations

from pathlib import Path
import re
from typing import Any

import config

AGENT_NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,39}$")


def is_valid_agent_name(name: str) -> bool:
    return bool(AGENT_NAME_RE.match(name))


class AgentProfileStore:
    """Manages agent system prompts stored under <agents_dir>/<name>/AGENT.md."""

    def __init__(self, agents_dir: Path | None = None) -> None:
        self._agents_dir = Path(agents_dir) if agents_dir is not None else None

    @property
    def agents_dir(self) -> Path:
        if self._agents_dir is not None:
            return self._agents_dir
        return config.BASE_DIR / "agents"

    def _resolve_profile_dir(self, name: str) -> Path:
        if not is_valid_agent_name(name):
            raise ValueError(f"Invalid agent name: {name!r}")
        root = self.agents_dir.resolve()
        target_dir = (self.agents_dir / name).resolve()
        if target_dir.parent != root:
            raise ValueError("Invalid agent path")
        return target_dir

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
                    "prompt": prompt_text,
                    "is_default": entry.name == "main",
                    "is_active": entry.name == active_name,
                }

        if "main" not in agents_by_name:
            agents_by_name["main"] = {
                "name": "main",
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

    def save_profile(self, name: str, prompt: str) -> Path:
        """Validate and persist an agent's AGENT.md file."""
        clean_name = name.strip()
        clean_prompt = prompt.strip()
        if not is_valid_agent_name(clean_name):
            raise ValueError("Имя агента должно содержать 1–40 латинских букв, цифр, '-' или '_'")
        if not clean_prompt:
            raise ValueError("Системная инструкция агента не может быть пустой")

        target_dir = self._resolve_profile_dir(clean_name)
        target_dir.mkdir(parents=True, exist_ok=True)
        prompt_file = target_dir / "AGENT.md"
        prompt_file.write_text(clean_prompt + "\n", encoding="utf-8")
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
        try:
            target_dir.rmdir()
        except OSError:
            pass
