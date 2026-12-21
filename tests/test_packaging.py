import importlib.util
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parent.parent
WIN_PKG_DIR = ROOT / "packaging" / "windows"


def _load_module(name: str, file_path: Path):
    spec = importlib.util.spec_from_file_location(name, file_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


win_build = _load_module("ronin_win_build", WIN_PKG_DIR / "build.py")
selfcheck = _load_module("ronin_win_selfcheck", WIN_PKG_DIR / "selfcheck.py")
stop_app = _load_module("ronin_win_stop_app", WIN_PKG_DIR / "stop_app.py")


class WindowsPackagingTests(unittest.TestCase):
    def test_stop_app_ancestor_chain_protects_self_and_parent(self) -> None:
        table = {
            100: (1, "explorer.exe"),
            200: (100, "RoninAssistant-Setup.exe"),
            300: (200, "python.exe"),
            400: (100, "pythonw.exe"),
        }
        protected = stop_app._get_ancestor_pids(table, 300)
        self.assertEqual(protected, {300, 200, 100, 1})
        self.assertNotIn(400, protected)

    def test_selfcheck_imports_succeed_in_dev_env(self) -> None:
        errors = selfcheck._check_imports()
        self.assertEqual(errors, [])

    def test_build_allowlist_and_lockfile_exist(self) -> None:
        self.assertTrue(win_build.LOCK_FILE.is_file())
        self.assertTrue(win_build.LAUNCHER_CS.is_file())
        self.assertTrue(win_build.NSI_SCRIPT.is_file())
        for rel in win_build.APP_ROOT_FILES:
            self.assertTrue((win_build.REPO_ROOT / rel).is_file(), f"Missing {rel}")
        for rel in win_build.APP_ROOT_DIRS:
            self.assertTrue((win_build.REPO_ROOT / rel).is_dir(), f"Missing {rel}")

    def test_nsis_script_preserves_user_data_and_validates_protected_dirs(self) -> None:
        nsi_text = win_build.NSI_SCRIPT.read_text(encoding="utf-8")
        self.assertTrue(nsi_text.isascii(), "ronin.nsi must stay pure ASCII English to avoid NSIS encoding issues")
        self.assertIn('!insertmacro MUI_LANGUAGE "English"', nsi_text)
        self.assertNotIn('MUI_LANGUAGE "Russian"', nsi_text)
        self.assertIn("RequestExecutionLevel user", nsi_text)
        self.assertIn('InstallDir "C:\\${APP_NAME}"', nsi_text)
        self.assertIn("${IfNot} ${FileExists} \"$INSTDIR\\.env\"", nsi_text)
        self.assertIn("$PROGRAMFILES64\\", nsi_text)
        self.assertIn("$PROGRAMFILES32\\", nsi_text)
        self.assertIn("IfSilent skip_user_data_prompt", nsi_text)


if __name__ == "__main__":
    unittest.main()
