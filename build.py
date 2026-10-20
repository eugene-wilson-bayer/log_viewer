"""Build a single-file Windows executable of the log viewer with PyInstaller.

Usage: py build.py [--clean]

The build runs in its own virtual environment (build/venv) with the tools pinned in
requirements-build.txt, so the result doesn't depend on what is installed globally.
The executable is written to dist/LogViewer.exe.

  --clean   delete the build venv and PyInstaller cache first and rebuild from scratch
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import venv
from pathlib import Path

APP_NAME = "LogViewer"
ROOT = Path(__file__).resolve().parent
ENTRY_POINT = ROOT / "log_viewer.py"
ICON = ROOT / "assets" / "log_viewer.ico"  # regenerate with tools/make_icon.py
REQUIREMENTS = ROOT / "requirements-build.txt"
BUILD_DIR = ROOT / "build"
VENV_DIR = BUILD_DIR / "venv"
WORK_DIR = BUILD_DIR / "pyinstaller"
DIST_DIR = ROOT / "dist"


def run(*args: str | Path) -> None:
    print(">", " ".join(str(a) for a in args), flush=True)
    subprocess.run([str(a) for a in args], check=True)


def venv_python() -> Path:
    return VENV_DIR / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def ensure_venv() -> Path:
    """Create the build venv if needed and install the pinned build requirements."""
    python = venv_python()
    if not python.exists():
        print(f"Creating build environment in {VENV_DIR}")
        venv.create(VENV_DIR, with_pip=True)
    # Skip pip when the installed requirements are already up to date.
    stamp = VENV_DIR / "requirements.installed"
    wanted = REQUIREMENTS.read_text()
    if not stamp.exists() or stamp.read_text() != wanted:
        run(python, "-m", "pip", "install", "--disable-pip-version-check", "-q", "-r", REQUIREMENTS)
        stamp.write_text(wanted)
    return python


def build(python: Path) -> Path:
    run(
        python, "-m", "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onefile",
        "--windowed",  # GUI app: no console window
        "--name", APP_NAME,
        "--icon", ICON,  # icon of the .exe file in Explorer
        "--add-data", f"{ICON}{os.pathsep}assets",  # bundled so the window/taskbar can use it at runtime
        "--distpath", DIST_DIR,
        "--workpath", WORK_DIR,
        "--specpath", BUILD_DIR,  # keep the generated .spec out of the source tree
        "--paths", ROOT,
        ENTRY_POINT,
    )
    return DIST_DIR / f"{APP_NAME}.exe"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--clean", action="store_true", help="rebuild the build environment from scratch")
    args = parser.parse_args()

    if os.name != "nt":
        print("Warning: PyInstaller builds for the OS it runs on; this will not produce a Windows .exe.",
              file=sys.stderr)
    if args.clean and BUILD_DIR.exists():
        print(f"Removing {BUILD_DIR}")
        shutil.rmtree(BUILD_DIR)

    try:
        exe = build(ensure_venv())
    except subprocess.CalledProcessError as exc:
        print(f"\nBuild failed (exit code {exc.returncode}).", file=sys.stderr)
        return 1

    size_mb = exe.stat().st_size / 1_000_000
    print(f"\nBuilt {exe} ({size_mb:.1f} MB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
