"""Runtime and packaging verification script for RoninAssistant Windows builds."""

from __future__ import annotations

import argparse
import importlib
from pathlib import Path
import sys
import threading

APP_DIR = Path(__file__).resolve().parent
if APP_DIR.name == "windows" and APP_DIR.parent.name == "packaging":
    APP_DIR = APP_DIR.parent.parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

REQUIRED_THIRD_PARTY = (
    "fastapi",
    "uvicorn",
    "openai",
    "pydantic",
    "PIL",
    "webview",
    "clr_loader",
    "pythonnet",
    "onnxruntime",
    "pypdf",
    "docx",
    "bs4",
    "ebooklib",
    "youtube_transcript_api",
    "rich",
    "prompt_toolkit",
)

REQUIRED_APP_MODULES = (
    "version",
    "paths",
    "config",
    "server",
    "core.agent",
    "bridge.bridge",
    "ui.desktop",
)


def _check_imports() -> list[str]:
    errors: list[str] = []
    for mod in REQUIRED_THIRD_PARTY + REQUIRED_APP_MODULES:
        try:
            importlib.import_module(mod)
        except Exception as exc:
            errors.append(f"Failed to import {mod}: {exc}")

    # Verify piper-tts wheel without tripping over app/piper_tts namespace folder.
    original_path = list(sys.path)
    try:
        sys.path = [p for p in sys.path if Path(p).resolve() != APP_DIR.resolve()]
        sys.modules.pop("piper_tts", None)
        mod = importlib.import_module("piper_tts")
        if not hasattr(mod, "PiperVoice"):
            errors.append("Imported piper_tts module is missing PiperVoice")
    except Exception as exc:
        errors.append(f"Failed to import PiperVoice from piper_tts: {exc}")
    finally:
        sys.path = original_path
    return errors


def _check_paths(expect_packaged: bool) -> list[str]:
    import config
    from paths import ensure_user_data_layout

    errors: list[str] = []
    paths = config.APP_PATHS
    if expect_packaged and not paths.is_packaged:
        errors.append(f"Expected packaged layout, got dev layout at {paths.app_dir}")
    if not paths.piper_worker_script.is_file():
        errors.append(f"Missing Piper worker script: {paths.piper_worker_script}")
    if paths.python_cli_exe.name.lower() == "pythonw.exe":
        errors.append(f"PIPER_PYTHON resolved to pythonw.exe instead of python.exe: {paths.python_cli_exe}")
    if not paths.python_cli_exe.is_file():
        errors.append(f"Missing console python.exe: {paths.python_cli_exe}")

    try:
        ensure_user_data_layout(paths)
        probe = paths.data_dir / ".selfcheck_write_test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink(missing_ok=True)
    except OSError as exc:
        errors.append(f"Data directory is not writable ({paths.data_dir}): {exc}")

    return errors


def _run_webview_smoke() -> list[str]:
    """Open a real WebView2 window, run a JS <-> Python callback, and close cleanly."""
    import webview

    result: dict[str, object] = {"called": False, "payload": None, "error": None}
    done = threading.Event()

    class _SmokeApi:
        def ping(self, value: str) -> str:
            result["called"] = True
            result["payload"] = value
            return f"pong:{value}"

    html = """<!doctype html>
<html><body><script>
window.addEventListener('pywebviewready', async function() {
  try {
    const res = await window.pywebview.api.ping('ronin-smoke');
    document.title = res;
  } catch (e) {
    document.title = 'ERR:' + e;
  }
});
</script></body></html>"""

    window = webview.create_window(
        "RoninAssistant Smoke",
        html=html,
        js_api=_SmokeApi(),
        width=320,
        height=200,
        hidden=True,
    )

    def _watcher() -> None:
        try:
            for _ in range(100):
                if result["called"]:
                    break
                done.wait(0.1)
        finally:
            try:
                window.destroy()
            except Exception as exc:
                result["error"] = str(exc)

    def _on_started() -> None:
        threading.Thread(target=_watcher, daemon=True).start()

    try:
        webview.start(_on_started)
    except Exception as exc:
        return [f"WebView2 smoke test failed to start: {exc}"]
    finally:
        done.set()

    if not result["called"] or result["payload"] != "ronin-smoke":
        return [f"WebView2 JS <-> Python bridge callback did not complete: {result}"]
    return []


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify RoninAssistant Windows runtime.")
    parser.add_argument("--packaged", action="store_true", help="Assert packaged self-contained layout")
    parser.add_argument("--webview-smoke", action="store_true", help="Run real WebView2 + JS bridge smoke test")
    parser.add_argument("--quiet", action="store_true", help="Suppress verbose OK output")
    args = parser.parse_args()

    errors: list[str] = []
    if sys.version_info < (3, 13):
        errors.append(f"Python 3.13+ required, got {sys.version}")

    errors.extend(_check_imports())
    if not errors:
        errors.extend(_check_paths(expect_packaged=args.packaged))
    if not errors and args.webview_smoke:
        errors.extend(_run_webview_smoke())

    if errors:
        for err in errors:
            sys.stderr.write(f"[FAIL] {err}\n")
        return 1

    if not args.quiet:
        import config

        print(
            f"[OK] RoninAssistant {config.APP_VERSION_STR} runtime verified "
            f"(Python {sys.version.split()[0]}, packaged={config.IS_PACKAGED}, root={config.INSTALL_ROOT})"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
