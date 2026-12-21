"""Canonical self-contained path resolution for dev, installed, and portable layouts."""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import shutil
import sys
from typing import Mapping

ROOT_MARKER_FILENAME = ".ronin_root"


@dataclass(frozen=True)
class AppPaths:
    """Resolved absolute paths separating application code from persistent user data."""

    app_dir: Path
    install_root: Path
    is_packaged: bool
    env_file: Path
    data_dir: Path
    agents_dir: Path
    workspace_dir: Path
    chats_db_path: Path
    memory_db_path: Path
    podcasts_dir: Path
    window_state_path: Path
    logs_dir: Path
    cli_history_path: Path
    piper_dir: Path
    piper_worker_script: Path
    piper_models_dir: Path
    python_cli_exe: Path
    bundled_agents_dir: Path


def resolve_console_python(executable: str | Path | None = None) -> Path:
    """Return a console-capable python.exe even when the GUI process was launched via pythonw.exe."""
    exe = Path(executable if executable is not None else sys.executable).expanduser()
    if exe.name.lower() == "pythonw.exe":
        sibling = exe.parent / "python.exe"
        if sibling.is_file():
            return sibling.resolve()
    return exe


def detect_install_root(
    app_dir: Path,
    env: Mapping[str, str] | None = None,
) -> tuple[Path, bool]:
    """Detect whether code runs from `<install_root>/app` (packaged) or directly from a dev repo."""
    source_env = os.environ if env is None else env
    resolved_app = app_dir.resolve()

    explicit_root = source_env.get("RONIN_ROOT_DIR", "").strip()
    if explicit_root:
        root = Path(explicit_root).expanduser().resolve()
        return root, root != resolved_app

    parent = resolved_app.parent
    if resolved_app.name.lower() == "app" and (
        (parent / "python").is_dir() or (parent / ROOT_MARKER_FILENAME).is_file()
    ):
        return parent.resolve(), True

    return resolved_app, False


def _resolve_optional_path(raw: str | None, base: Path, default: Path) -> Path:
    if raw is None or not raw.strip():
        return default.resolve()
    candidate = Path(raw.strip()).expanduser()
    if candidate.is_absolute():
        return candidate.resolve()
    return (base / candidate).resolve()


def resolve_app_paths(
    app_dir: Path,
    env: Mapping[str, str] | None = None,
    executable: str | Path | None = None,
) -> AppPaths:
    """Resolve all application and data directories without depending on cwd or LOCALAPPDATA."""
    source_env = os.environ if env is None else env
    resolved_app = app_dir.resolve()
    install_root, is_packaged = detect_install_root(resolved_app, env=source_env)

    data_dir = _resolve_optional_path(
        source_env.get("RONIN_DATA_DIR"),
        install_root,
        install_root / "data",
    )
    agents_dir = _resolve_optional_path(
        source_env.get("RONIN_AGENTS_DIR"),
        install_root,
        install_root / "agents",
    )
    workspace_dir = _resolve_optional_path(
        source_env.get("WORKSPACE_DIR"),
        install_root,
        install_root / "workspace",
    )
    memory_db_path = _resolve_optional_path(
        source_env.get("MEMORY_DB_PATH"),
        install_root,
        data_dir / "memory.db",
    )
    podcasts_dir = _resolve_optional_path(
        source_env.get("PODCASTS_DIR"),
        install_root,
        data_dir / "podcasts",
    )
    piper_dir = _resolve_optional_path(
        source_env.get("PIPER_DIR"),
        resolved_app,
        resolved_app / "piper_tts",
    )
    piper_worker_script = _resolve_optional_path(
        source_env.get("PIPER_WORKER_SCRIPT"),
        resolved_app,
        piper_dir / "piper_podcast_worker.py",
    )
    default_piper_models = (data_dir / "piper_models") if is_packaged else (piper_dir / "models")
    piper_models_dir = _resolve_optional_path(
        source_env.get("PIPER_MODELS_DIR"),
        install_root,
        default_piper_models,
    )

    raw_piper_python = source_env.get("PIPER_PYTHON", "").strip()
    python_cli_exe = (
        Path(raw_piper_python).expanduser()
        if raw_piper_python
        else resolve_console_python(executable)
    )

    bundled_defaults = resolved_app / "defaults" / "agents"
    bundled_agents_dir = bundled_defaults if bundled_defaults.is_dir() else (resolved_app / "agents")
    cli_history_path = (data_dir / ".chat_history") if is_packaged else (install_root / ".chat_history")

    return AppPaths(
        app_dir=resolved_app,
        install_root=install_root,
        is_packaged=is_packaged,
        env_file=(install_root / ".env").resolve(),
        data_dir=data_dir,
        agents_dir=agents_dir,
        workspace_dir=workspace_dir,
        chats_db_path=(data_dir / "chats.db").resolve(),
        memory_db_path=memory_db_path,
        podcasts_dir=podcasts_dir,
        window_state_path=(data_dir / "window_state.json").resolve(),
        logs_dir=(data_dir / "logs").resolve(),
        cli_history_path=cli_history_path.resolve(),
        piper_dir=piper_dir,
        piper_worker_script=piper_worker_script,
        piper_models_dir=piper_models_dir,
        python_cli_exe=python_cli_exe,
        bundled_agents_dir=bundled_agents_dir.resolve(),
    )


def ensure_user_data_layout(paths: AppPaths) -> None:
    """Create persistent user directories and seed default agent profile without overwriting user files."""
    for directory in (paths.data_dir, paths.logs_dir, paths.workspace_dir, paths.agents_dir):
        directory.mkdir(parents=True, exist_ok=True)
    if paths.is_packaged:
        paths.piper_models_dir.mkdir(parents=True, exist_ok=True)
        default_main = paths.bundled_agents_dir / "main" / "AGENT.md"
        target_main = paths.agents_dir / "main" / "AGENT.md"
        if default_main.is_file() and not target_main.is_file():
            target_main.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(default_main, target_main)
