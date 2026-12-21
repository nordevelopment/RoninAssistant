from pathlib import Path
import tempfile
import unittest

from paths import (
    ROOT_MARKER_FILENAME,
    detect_install_root,
    ensure_user_data_layout,
    resolve_app_paths,
    resolve_console_python,
)


class AppPathsTests(unittest.TestCase):
    def test_dev_layout_uses_repo_root(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo_dir = Path(tmp) / "RoninAssistant"
            repo_dir.mkdir()

            root, is_packaged = detect_install_root(repo_dir, env={})
            self.assertEqual(root, repo_dir.resolve())
            self.assertFalse(is_packaged)

            paths = resolve_app_paths(repo_dir, env={}, executable=repo_dir / ".venv" / "Scripts" / "python.exe")
            self.assertEqual(paths.install_root, repo_dir.resolve())
            self.assertEqual(paths.data_dir, (repo_dir / "data").resolve())
            self.assertEqual(paths.agents_dir, (repo_dir / "agents").resolve())
            self.assertEqual(paths.workspace_dir, (repo_dir / "workspace").resolve())
            self.assertEqual(paths.piper_models_dir, (repo_dir / "piper_tts" / "models").resolve())
            self.assertEqual(paths.cli_history_path, (repo_dir / ".chat_history").resolve())

    def test_packaged_self_contained_layout_separates_app_from_user_data(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            # Simulates E:\App\RoninAssistant or paths with spaces and Unicode
            install_root = Path(tmp) / "Apps Тест" / "RoninAssistant"
            app_dir = install_root / "app"
            python_dir = install_root / "python"
            (app_dir / "defaults" / "agents" / "main").mkdir(parents=True)
            (app_dir / "defaults" / "agents" / "main" / "AGENT.md").write_text("Default prompt", encoding="utf-8")
            python_dir.mkdir(parents=True)
            (python_dir / "python.exe").write_bytes(b"")
            (python_dir / "pythonw.exe").write_bytes(b"")

            paths = resolve_app_paths(app_dir, env={}, executable=python_dir / "pythonw.exe")
            self.assertTrue(paths.is_packaged)
            self.assertEqual(paths.install_root, install_root.resolve())
            self.assertEqual(paths.app_dir, app_dir.resolve())
            self.assertEqual(paths.env_file, (install_root / ".env").resolve())
            self.assertEqual(paths.data_dir, (install_root / "data").resolve())
            self.assertEqual(paths.agents_dir, (install_root / "agents").resolve())
            self.assertEqual(paths.workspace_dir, (install_root / "workspace").resolve())
            self.assertEqual(paths.chats_db_path, (install_root / "data" / "chats.db").resolve())
            self.assertEqual(paths.memory_db_path, (install_root / "data" / "memory.db").resolve())
            self.assertEqual(paths.podcasts_dir, (install_root / "data" / "podcasts").resolve())
            self.assertEqual(paths.window_state_path, (install_root / "data" / "window_state.json").resolve())
            self.assertEqual(paths.piper_worker_script, (app_dir / "piper_tts" / "piper_podcast_worker.py").resolve())
            self.assertEqual(paths.piper_models_dir, (install_root / "data" / "piper_models").resolve())
            self.assertEqual(paths.python_cli_exe, (python_dir / "python.exe").resolve())

            ensure_user_data_layout(paths)
            seeded_agent = paths.agents_dir / "main" / "AGENT.md"
            self.assertTrue(seeded_agent.is_file())
            self.assertEqual(seeded_agent.read_text(encoding="utf-8"), "Default prompt")

            # Must not overwrite user's customized AGENT.md on subsequent runs or upgrades
            seeded_agent.write_text("Custom prompt", encoding="utf-8")
            ensure_user_data_layout(paths)
            self.assertEqual(seeded_agent.read_text(encoding="utf-8"), "Custom prompt")

    def test_root_marker_and_console_python_resolution(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "RoninAssistant"
            app_dir = root / "app"
            app_dir.mkdir(parents=True)
            (root / ROOT_MARKER_FILENAME).write_text("1", encoding="utf-8")

            detected, is_packaged = detect_install_root(app_dir, env={})
            self.assertEqual(detected, root.resolve())
            self.assertTrue(is_packaged)

            # Without sibling python.exe, returns original path untouched
            lone_pyw = root / "pythonw.exe"
            self.assertEqual(resolve_console_python(lone_pyw), lone_pyw)


if __name__ == "__main__":
    unittest.main()
