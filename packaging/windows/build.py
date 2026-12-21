"""Build self-contained Windows x64 staging tree, Portable ZIP, and NSIS installer."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import urllib.request
import zipfile

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from version import APP_NAME, APP_VERSION_STR

# Pinned CPython 3.13 Windows x64 runtime from astral-sh/python-build-standalone
PBS_TAG = "20261215"
PBS_PYTHON_VERSION = "3.13.18"
PBS_ARCHIVE_NAME = f"cpython-{PBS_PYTHON_VERSION}+{PBS_TAG}-x86_64-pc-windows-msvc-install_only_stripped.tar.gz"
PBS_DOWNLOAD_URL = f"https://github.com/astral-sh/python-build-standalone/releases/download/{PBS_TAG}/{PBS_ARCHIVE_NAME}"
PBS_SHA256 = "8eeb270d51cc9cd544cb6c314719f170b251859b61016ec7915494d016ef5932"

PACKAGING_DIR = REPO_ROOT / "packaging" / "windows"
LOCK_FILE = PACKAGING_DIR / "requirements-win.lock"
LAUNCHER_CS = PACKAGING_DIR / "launcher.cs"
NSI_SCRIPT = PACKAGING_DIR / "ronin.nsi"
CACHE_DIR = REPO_ROOT / ".build_cache"
STAGE_DIR = REPO_ROOT / "build" / "staging"
DIST_DIR = REPO_ROOT / "dist"

APP_ROOT_FILES = (
    "version.py",
    "paths.py",
    "config.py",
    "compat.py",
    "helpers.py",
    "server.py",
    "main.py",
    ".env.example",
    "LICENSE",
)

APP_ROOT_DIRS = (
    "bridge",
    "core",
    "tools",
    "ui",
)

VCRUNTIME_DLLS = (
    "msvcp140.dll",
    "msvcp140_1.dll",
    "msvcp140_2.dll",
    "msvcp140_atomic_wait.dll",
    "msvcp140_codecvt_ids.dll",
    "vcruntime140.dll",
    "vcruntime140_1.dll",
)

STDLIB_PRUNE_PATHS = (
    "Lib/test",
    "Lib/idlelib",
    "Lib/tkinter",
    "Lib/turtledemo",
    "tcl",
)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def run_cmd(cmd: list[str], *, cwd: Path | None = None, env: dict[str, str] | None = None) -> None:
    print(f"+ {' '.join(cmd)}")
    subprocess.run(cmd, cwd=str(cwd) if cwd else None, env=env, check=True)


def find_uv() -> Path:
    found = shutil.which("uv")
    if found:
        return Path(found)
    candidate = Path.home() / ".local" / "bin" / "uv.exe"
    if candidate.is_file():
        return candidate
    raise FileNotFoundError("`uv` executable not found in PATH or ~/.local/bin/uv.exe")


def find_csc() -> Path:
    candidates = (
        Path(r"C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe"),
        Path(r"C:\Windows\Microsoft.NET\Framework\v4.0.30319\csc.exe"),
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise FileNotFoundError("Microsoft .NET csc.exe compiler not found in C:\\Windows\\Microsoft.NET")


def find_makensis() -> Path:
    found = shutil.which("makensis")
    if found:
        return Path(found)
    candidates = (
        Path(r"C:\Program Files (x86)\NSIS\makensis.exe"),
        Path(r"C:\Program Files\NSIS\makensis.exe"),
        Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "NSIS" / "makensis.exe",
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise FileNotFoundError("NSIS compiler makensis.exe not found. Install NSIS.NSIS (winget install NSIS.NSIS).")


def download_verified_python_archive() -> Path:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    archive_path = CACHE_DIR / PBS_ARCHIVE_NAME
    if archive_path.is_file():
        actual = sha256_file(archive_path)
        if actual == PBS_SHA256:
            print(f"[cache] Verified {archive_path.name} ({actual[:12]}...)")
            return archive_path
        print(f"[cache] Checksum mismatch for cached {archive_path.name}; re-downloading.")
        archive_path.unlink()

    part_path = CACHE_DIR / f"{PBS_ARCHIVE_NAME}.part"
    print(f"[download] Fetching {PBS_DOWNLOAD_URL}")
    urllib.request.urlretrieve(PBS_DOWNLOAD_URL, part_path)
    actual = sha256_file(part_path)
    if actual != PBS_SHA256:
        part_path.unlink(missing_ok=True)
        raise RuntimeError(
            f"SHA-256 mismatch for {PBS_ARCHIVE_NAME}: expected {PBS_SHA256}, got {actual}"
        )
    part_path.replace(archive_path)
    print(f"[download] Verified SHA-256: {actual}")
    return archive_path


def extract_python_runtime(archive_path: Path, stage_dir: Path) -> Path:
    print(f"[extract] Extracting {archive_path.name} -> {stage_dir}")
    with tarfile.open(archive_path, "r:gz") as tar:
        tar.extractall(path=stage_dir, filter="data")

    python_dir = stage_dir / "python"
    if not (python_dir / "python.exe").is_file() or not (python_dir / "pythonw.exe").is_file():
        raise RuntimeError(f"Extracted runtime missing python.exe or pythonw.exe in {python_dir}")

    for rel in STDLIB_PRUNE_PATHS:
        target = python_dir / rel
        if target.is_dir():
            shutil.rmtree(target)
    return python_dir


def bundle_vcruntime_dlls(python_dir: Path) -> list[str]:
    """Ensure VC++ runtime DLLs required by onnxruntime are present beside python.exe."""
    system32 = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"
    copied: list[str] = []
    for dll_name in VCRUNTIME_DLLS:
        dest = python_dir / dll_name
        if dest.is_file():
            continue
        src = system32 / dll_name
        if src.is_file():
            shutil.copy2(src, dest)
            copied.append(dll_name)
    print(f"[runtime] Bundled VC++ DLLs into python/: {', '.join(copied) if copied else 'already present'}")
    return copied


def install_dependencies(uv_exe: Path, python_dir: Path) -> None:
    if not LOCK_FILE.is_file():
        raise FileNotFoundError(f"Lock file missing: {LOCK_FILE}")
    site_packages = python_dir / "Lib" / "site-packages"
    site_packages.mkdir(parents=True, exist_ok=True)
    run_cmd(
        [
            str(uv_exe),
            "pip",
            "install",
            "--target",
            str(site_packages),
            "--python-platform",
            "x86_64-pc-windows-msvc",
            "--python-version",
            "3.13",
            "--link-mode=copy",
            "--require-hashes",
            "-r",
            str(LOCK_FILE),
        ]
    )


def _ignore_copy(_dir: str, entries: list[str]) -> set[str]:
    return {name for name in entries if name == "__pycache__" or name.endswith((".pyc", ".pyo"))}


def copy_application_files(stage_dir: Path) -> Path:
    app_dir = stage_dir / "app"
    app_dir.mkdir(parents=True, exist_ok=True)

    for rel_file in APP_ROOT_FILES:
        src = REPO_ROOT / rel_file
        if not src.is_file():
            raise FileNotFoundError(f"Required app file missing: {src}")
        shutil.copy2(src, app_dir / rel_file)

    for rel_dir in APP_ROOT_DIRS:
        src_dir = REPO_ROOT / rel_dir
        if not src_dir.is_dir():
            raise FileNotFoundError(f"Required app dir missing: {src_dir}")
        shutil.copytree(src_dir, app_dir / rel_dir, ignore=_ignore_copy)

    # Piper worker code only (never bundle ~500MB user models inside app/)
    piper_dest = app_dir / "piper_tts"
    piper_dest.mkdir(parents=True, exist_ok=True)
    shutil.copy2(REPO_ROOT / "piper_tts" / "piper_podcast_worker.py", piper_dest / "piper_podcast_worker.py")

    # Packaging runtime helpers (selfcheck & safe process stopper)
    pkg_dest = app_dir / "packaging" / "windows"
    pkg_dest.mkdir(parents=True, exist_ok=True)
    for helper in ("selfcheck.py", "stop_app.py"):
        shutil.copy2(PACKAGING_DIR / helper, pkg_dest / helper)

    # Default agent prompt template (seeded into <root>/agents/main/AGENT.md on first run)
    default_agent = REPO_ROOT / "agents" / "main" / "AGENT.md"
    if default_agent.is_file():
        target = app_dir / "defaults" / "agents" / "main" / "AGENT.md"
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(default_agent, target)

    # Clean any stray pycache across staging
    for cache_dir in list(stage_dir.rglob("__pycache__")):
        if cache_dir.is_dir():
            shutil.rmtree(cache_dir)

    return app_dir


def generate_icon(dest_ico: Path) -> Path:
    from ui.win_tray import create_app_icon_file

    tmp_ico = create_app_icon_file(prefix="ronin_build_")
    try:
        dest_ico.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(tmp_ico, dest_ico)
    finally:
        tmp_ico.unlink(missing_ok=True)
    print(f"[icon] Generated {dest_ico} ({dest_ico.stat().st_size} bytes)")
    return dest_ico


def compile_launcher(stage_dir: Path, icon_path: Path) -> Path:
    csc_exe = find_csc()
    launcher_exe = stage_dir / f"{APP_NAME}.exe"
    run_cmd(
        [
            str(csc_exe),
            "/nologo",
            "/optimize+",
            "/platform:x64",
            "/target:winexe",
            f"/win32icon:{icon_path}",
            "/reference:System.Windows.Forms.dll",
            f"/out:{launcher_exe}",
            str(LAUNCHER_CS),
        ]
    )

    cli_cmd = stage_dir / f"{APP_NAME}-CLI.cmd"
    cli_cmd.write_text(
        "@echo off\r\n"
        "setlocal\r\n"
        'set "RONIN_ROOT_DIR=%~dp0"\r\n'
        'set "PYTHONUTF8=1"\r\n'
        '"%~dp0python\\python.exe" -X utf8 "%~dp0app\\main.py" %*\r\n',
        encoding="utf-8",
    )
    return launcher_exe


def write_manifest_and_marker(stage_dir: Path, app_dir: Path, vcruntime_dlls: list[str]) -> None:
    (stage_dir / ".ronin_root").write_text(f"{APP_NAME} {APP_VERSION_STR}\n", encoding="utf-8")
    file_count = sum(1 for p in stage_dir.rglob("*") if p.is_file())
    manifest = {
        "app_name": APP_NAME,
        "app_version": APP_VERSION_STR,
        "python_version": PBS_PYTHON_VERSION,
        "python_release_tag": PBS_TAG,
        "python_archive": PBS_ARCHIVE_NAME,
        "python_sha256": PBS_SHA256,
        "vcruntime_dlls": vcruntime_dlls,
        "file_count": file_count,
        "built_at_utc": datetime.now(timezone.utc).isoformat(),
    }
    (app_dir / "build_manifest.json").write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    print(f"[manifest] {file_count} files staged for {APP_NAME} {APP_VERSION_STR}")


def run_staged_selfcheck(stage_dir: Path, *, webview_smoke: bool) -> None:
    python_exe = stage_dir / "python" / "python.exe"
    selfcheck = stage_dir / "app" / "packaging" / "windows" / "selfcheck.py"
    cmd = [str(python_exe), "-B", "-X", "utf8", str(selfcheck), "--packaged"]
    if webview_smoke:
        cmd.append("--webview-smoke")

    # Run from an unrelated cwd with a clean environment (no venv on PATH)
    clean_env = {
        k: v
        for k, v in os.environ.items()
        if k.upper() not in {"VIRTUAL_ENV", "PYTHONPATH", "PYTHONHOME"}
    }
    clean_env["PYTHONUTF8"] = "1"
    run_cmd(cmd, cwd=REPO_ROOT.parent, env=clean_env)

    # Remove directories created by selfcheck so staging stays clean (no empty user data shipped)
    for runtime_dir in ("data", "agents", "workspace"):
        target = stage_dir / runtime_dir
        if target.is_dir():
            shutil.rmtree(target)


def build_portable_zip(stage_dir: Path, dist_dir: Path) -> Path:
    dist_dir.mkdir(parents=True, exist_ok=True)
    zip_path = dist_dir / f"{APP_NAME}-{APP_VERSION_STR}-win64-portable.zip"
    if zip_path.is_file():
        zip_path.unlink()

    root_prefix = f"{APP_NAME}-{APP_VERSION_STR}-portable"
    print(f"[portable] Packing {zip_path.name}...")
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for file_path in sorted(stage_dir.rglob("*")):
            if not file_path.is_file():
                continue
            rel = file_path.relative_to(stage_dir)
            zf.write(file_path, arcname=f"{root_prefix}/{rel.as_posix()}")
        # Include starter .env from .env.example in portable root
        env_example = stage_dir / "app" / ".env.example"
        if env_example.is_file():
            zf.write(env_example, arcname=f"{root_prefix}/.env")

    size_mb = zip_path.stat().st_size / (1024 * 1024)
    print(f"[portable] Built {zip_path} ({size_mb:.1f} MB)")
    return zip_path


def build_nsis_installer(stage_dir: Path, dist_dir: Path, icon_path: Path) -> Path:
    makensis_exe = find_makensis()
    dist_dir.mkdir(parents=True, exist_ok=True)
    installer_path = dist_dir / f"{APP_NAME}-Setup-{APP_VERSION_STR}-x64.exe"
    run_cmd(
        [
            str(makensis_exe),
            "/V2",
            f"/DVERSION={APP_VERSION_STR}",
            f"/DSTAGE={stage_dir}",
            f"/DOUT={installer_path}",
            f"/DICON={icon_path}",
            str(NSI_SCRIPT),
        ]
    )
    if not installer_path.is_file():
        raise FileNotFoundError(f"Expected NSIS output missing: {installer_path}")
    size_mb = installer_path.stat().st_size / (1024 * 1024)
    print(f"[installer] Built {installer_path} ({size_mb:.1f} MB)")
    return installer_path


def write_checksums(dist_dir: Path, artifacts: list[Path]) -> Path:
    sums_path = dist_dir / "SHA256SUMS.txt"
    lines = [f"{sha256_file(path)}  {path.name}" for path in artifacts if path.is_file()]
    sums_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"[checksums] Wrote {sums_path}")
    return sums_path


def main() -> int:
    parser = argparse.ArgumentParser(description="Build RoninAssistant Windows x64 installer and portable ZIP.")
    parser.add_argument("--stage-only", action="store_true", help="Assemble staging tree and run selfcheck only")
    parser.add_argument("--skip-webview-smoke", action="store_true", help="Skip live WebView2 window smoke test")
    parser.add_argument("--skip-portable", action="store_true", help="Skip portable ZIP creation")
    parser.add_argument("--skip-installer", action="store_true", help="Skip NSIS .exe creation")
    args = parser.parse_args()

    uv_exe = find_uv()
    archive_path = download_verified_python_archive()

    if STAGE_DIR.exists():
        shutil.rmtree(STAGE_DIR)
    STAGE_DIR.mkdir(parents=True, exist_ok=True)

    python_dir = extract_python_runtime(archive_path, STAGE_DIR)
    vc_dlls = bundle_vcruntime_dlls(python_dir)
    install_dependencies(uv_exe, python_dir)
    app_dir = copy_application_files(STAGE_DIR)

    icon_path = generate_icon(STAGE_DIR / "ronin.ico")
    shutil.copy2(icon_path, PACKAGING_DIR / "ronin.ico")
    compile_launcher(STAGE_DIR, icon_path)
    write_manifest_and_marker(STAGE_DIR, app_dir, vc_dlls)

    run_staged_selfcheck(STAGE_DIR, webview_smoke=not args.skip_webview_smoke)

    if args.stage_only:
        print(f"[done] Staging ready at {STAGE_DIR}")
        return 0

    artifacts: list[Path] = []
    if not args.skip_portable:
        artifacts.append(build_portable_zip(STAGE_DIR, DIST_DIR))
    if not args.skip_installer:
        artifacts.append(build_nsis_installer(STAGE_DIR, DIST_DIR, icon_path))
    all_dist_artifacts = sorted(
        p for p in DIST_DIR.glob(f"{APP_NAME}-*") if p.is_file() and p.suffix.lower() in {".exe", ".zip"}
    )
    if all_dist_artifacts:
        write_checksums(DIST_DIR, all_dist_artifacts)

    print("[done] Windows build complete.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
