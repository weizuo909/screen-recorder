# -*- coding: utf-8 -*-
"""Reliable build+deploy for stamped/plain layouts (ASCII-safe)."""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
OUT = ROOT.parent
PY = sys.executable
DIST_EXE = ROOT / "dist" / "ScreenRecorder" / "ScreenRecorder.exe"
DIST_INTERNAL = ROOT / "dist" / "ScreenRecorder" / "_internal"
STAMP_JSON = OUT / "屏幕录制工具.zhstamp.json"
CORE_EXE = OUT / "屏幕录制工具.zhcore.exe"
PLAIN_EXE = OUT / "屏幕录制工具.exe"
OUT_INTERNAL = OUT / "_internal"


def run(cmd: list[str], cwd: Path | None = None) -> None:
    print("+", " ".join(cmd), flush=True)
    r = subprocess.run(cmd, cwd=str(cwd or ROOT))
    if r.returncode != 0:
        raise SystemExit(r.returncode)


def main() -> None:
    print("[1/5] tests", flush=True)
    run([PY, "-m", "pytest", str(ROOT / "tests")])

    print("[2/5] logo", flush=True)
    run([PY, str(ROOT / "make_logo.py")])

    print("[3/5] pyinstaller", flush=True)
    run(
        [
            PY,
            "-m",
            "PyInstaller",
            "--noconfirm",
            "--clean",
            "--name",
            "ScreenRecorder",
            "--windowed",
            "--icon",
            str(ROOT / "assets" / "logo.ico"),
            "--add-data",
            "assets;assets",
            "--hidden-import",
            "mss",
            "--hidden-import",
            "cv2",
            "--hidden-import",
            "sounddevice",
            "--hidden-import",
            "soundcard",
            "--hidden-import",
            "soundfile",
            "--hidden-import",
            "imageio_ffmpeg",
            "--hidden-import",
            "numpy",
            "--hidden-import",
            "win32gui",
            "--hidden-import",
            "win32con",
            "--hidden-import",
            "win32process",
            "--collect-all",
            "imageio_ffmpeg",
            "main.py",
        ]
    )

    print("[4/5] verify", flush=True)
    run([PY, str(ROOT / "verify_build.py"), str(DIST_EXE)])

    print("[5/5] deploy", flush=True)
    if not DIST_EXE.is_file():
        raise SystemExit(f"missing {DIST_EXE}")

    logo_png = ROOT / "assets" / "logo.png"
    logo_ico = ROOT / "assets" / "logo.ico"
    if logo_png.is_file():
        shutil.copy2(logo_png, OUT / "屏幕录制工具.png")
    if logo_ico.is_file():
        shutil.copy2(logo_ico, OUT / "屏幕录制工具.ico")

    if OUT_INTERNAL.exists():
        shutil.rmtree(OUT_INTERNAL, ignore_errors=True)
    shutil.copytree(DIST_INTERNAL, OUT_INTERNAL)

    if STAMP_JSON.is_file():
        shutil.copy2(DIST_EXE, CORE_EXE)
        print(f"Build OK [stamped] core -> {CORE_EXE}")
        print(f"runtime -> {OUT_INTERNAL}")
        print(f"shell left unchanged: {PLAIN_EXE}")
    else:
        shutil.copy2(DIST_EXE, PLAIN_EXE)
        print(f"Build OK -> {PLAIN_EXE}")


if __name__ == "__main__":
    main()
