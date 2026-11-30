from __future__ import annotations

import sys
from pathlib import Path
from types import CodeType

from PyInstaller.archive.readers import CArchiveReader


REQUIRED_ANNOTATOR_METHODS = {
    "_on_double",
    "_begin_edit_text",
    "_on_delete_key",
    "_schedule_ime_pin",
}
REQUIRED_BUILD_REVISION = "20260717-ime-toplevel-repin-v1"


def walk_code(code: CodeType):
    yield code
    for value in code.co_consts:
        if isinstance(value, CodeType):
            yield from walk_code(value)


def verify(exe_path: Path) -> None:
    if not exe_path.is_file():
        raise SystemExit(f"FAIL: build artifact not found: {exe_path}")

    archive = CArchiveReader(str(exe_path))
    pyz = archive.open_embedded_archive("PYZ.pyz")
    module_code = pyz.extract("annotator")
    class_code = next(
        (code for code in walk_code(module_code) if code.co_name == "AnnotatorOverlay"),
        None,
    )
    if class_code is None:
        raise SystemExit("FAIL: AnnotatorOverlay class code not found")
    if REQUIRED_BUILD_REVISION not in module_code.co_consts:
        raise SystemExit(
            f"FAIL: annotator build revision missing: {REQUIRED_BUILD_REVISION}"
        )

    found = {
        value.co_name
        for value in class_code.co_consts
        if isinstance(value, CodeType)
    }
    missing = REQUIRED_ANNOTATOR_METHODS - found
    if missing:
        raise SystemExit(f"FAIL: missing annotator methods: {sorted(missing)}")

    print(
        f"PASS: {exe_path} contains "
        f"{sorted(REQUIRED_ANNOTATOR_METHODS)}"
    )


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("usage: verify_build.py <ScreenRecorder.exe>")
    verify(Path(sys.argv[1]).resolve())
