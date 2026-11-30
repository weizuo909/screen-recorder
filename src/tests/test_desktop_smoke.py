from __future__ import annotations

import ctypes
import json
import os
import subprocess
import time
from pathlib import Path

import pytest


APP_EXE = os.environ.get("SCREEN_RECORDER_EXE", "").strip()
pytestmark = pytest.mark.skipif(
    not APP_EXE,
    reason="Set SCREEN_RECORDER_EXE to run the visible packaged-app smoke test.",
)


def _wait_window(title: str, timeout: float = 15.0):
    from pywinauto import Desktop

    window = Desktop(backend="win32").window(title=title)
    window.wait("visible", timeout=timeout)
    return window


def _wait_pid_exit(pid: int, timeout: float = 10.0) -> None:
    synchronize = 0x00100000
    wait_object_0 = 0
    handle = ctypes.windll.kernel32.OpenProcess(synchronize, False, int(pid))
    if not handle:
        return
    try:
        result = ctypes.windll.kernel32.WaitForSingleObject(
            handle,
            max(1, int(timeout * 1000)),
        )
        assert result == wait_object_0, f"process {pid} did not exit in {timeout}s"
    finally:
        ctypes.windll.kernel32.CloseHandle(handle)


def _wait_until(fn, timeout: float = 15.0):
    end = time.time() + timeout
    while time.time() < end:
        value = fn()
        if value:
            return value
        time.sleep(0.05)
    raise TimeoutError("desktop smoke condition was not met")


def test_packaged_app_repeatedly_launches_and_exits_cleanly():
    executable = Path(APP_EXE)
    assert executable.is_file()

    for _ in range(3):
        shell = subprocess.Popen([str(executable)])
        window = _wait_window("屏幕录制工具")
        core_pid = window.process_id()
        try:
            assert window.is_visible()
            window.close()
            _wait_pid_exit(core_pid)
        finally:
            try:
                window.close()
            except Exception:
                pass
        shell.wait(timeout=10)
        assert shell.returncode == 0


def test_packaged_app_records_shows_progress_and_safely_exits(tmp_path: Path):
    from ctypes import wintypes

    executable = Path(APP_EXE)
    profile = tmp_path / "profile"
    output_dir = tmp_path / "videos"
    profile.mkdir()
    output_dir.mkdir()
    (profile / ".screen_recorder_tool.json").write_text(
        json.dumps(
            {
                "prefs_version": 4,
                "save_dir": str(output_dir),
                "sys_audio": False,
                "mic_audio": False,
                "audio_gain": "1.0",
                "fps": "15",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    environment = os.environ.copy()
    environment["USERPROFILE"] = str(profile)
    shell = subprocess.Popen([str(executable)], env=environment)
    window = _wait_window("屏幕录制工具")
    pid = window.process_id()
    hwnd = window.handle
    user32 = ctypes.windll.user32

    def rect_and_height():
        rect = wintypes.RECT()
        if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return None, 0
        return rect, int(rect.bottom - rect.top)

    def height() -> int:
        return rect_and_height()[1]

    idle_rect = window.rectangle()
    idle_height = idle_rect.height()
    user32.SetCursorPos(
        (idle_rect.left + idle_rect.right) // 2,
        (idle_rect.top + idle_rect.bottom) // 2,
    )
    user32.mouse_event(0x0002, 0, 0, 0, 0)
    user32.mouse_event(0x0004, 0, 0, 0, 0)
    recording_height = _wait_until(
        lambda: current if (current := height()) > idle_height + 60 else 0
    )
    time.sleep(0.5)

    recording_rect, _ = rect_and_height()
    assert recording_rect is not None
    initial_ball_center = (
        (recording_rect.left + recording_rect.right) // 2,
        recording_rect.bottom - idle_height // 2,
    )

    work_area = wintypes.RECT()
    assert user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(work_area), 0)
    ball_center = (
        (work_area.left + work_area.right) // 2,
        (work_area.top + work_area.bottom) // 2,
    )
    other = idle_height - idle_height // 2
    bottom_right_center = (work_area.right - other, work_area.bottom - other)
    user32.SetCursorPos(*initial_ball_center)
    user32.mouse_event(0x0002, 0, 0, 0, 0)
    time.sleep(0.1)
    user32.SetCursorPos(*bottom_right_center)
    time.sleep(0.2)
    user32.mouse_event(0x0004, 0, 0, 0, 0)
    _wait_until(
        lambda: current
        if (
            (current := rect_and_height()[0]) is not None
            and current.right == work_area.right
            and current.bottom == work_area.bottom
        )
        else None
    )

    # 从右下精确边缘再拖回中央，后续状态切换以中央锚点检查逐像素稳定性。
    user32.SetCursorPos(*bottom_right_center)
    user32.mouse_event(0x0002, 0, 0, 0, 0)
    time.sleep(0.1)
    user32.SetCursorPos(*ball_center)
    time.sleep(0.2)
    user32.mouse_event(0x0004, 0, 0, 0, 0)
    _wait_until(
        lambda: current
        if (
            (current := rect_and_height()[0]) is not None
            and (current.left + current.right) // 2 == ball_center[0]
            and current.bottom - idle_height // 2 == ball_center[1]
        )
        else None
    )

    user32.SetCursorPos(*ball_center)
    user32.mouse_event(0x0002, 0, 0, 0, 0)
    user32.mouse_event(0x0004, 0, 0, 0, 0)
    time.sleep(0.5)
    paused_rect, _ = rect_and_height()
    assert paused_rect is not None
    assert (
        (paused_rect.left + paused_rect.right) // 2,
        paused_rect.bottom - idle_height // 2,
    ) == ball_center

    user32.SetCursorPos(*ball_center)
    user32.mouse_event(0x0002, 0, 0, 0, 0)
    user32.mouse_event(0x0004, 0, 0, 0, 0)
    time.sleep(0.5)
    resumed_rect, _ = rect_and_height()
    assert resumed_rect is not None
    assert (
        (resumed_rect.left + resumed_rect.right) // 2,
        resumed_rect.bottom - idle_height // 2,
    ) == ball_center
    time.sleep(0.7)

    # 点击录制状态下主球正上方的红色「结束保存」pill，而不是关闭窗口。
    stop_center = (
        ball_center[0],
        ball_center[1] - idle_height // 2 - idle_height // 4,
    )
    user32.SetCursorPos(*stop_center)
    user32.mouse_event(0x0002, 0, 0, 0, 0)
    user32.mouse_event(0x0004, 0, 0, 0, 0)
    progress_seen = False
    finalizing_center = None
    deadline = time.time() + 40
    while time.time() < deadline:
        current_rect, current = rect_and_height()
        if idle_height < current < recording_height:
            progress_seen = True
            finalizing_center = (
                (current_rect.left + current_rect.right) // 2,
                current_rect.top + idle_height // 2,
            )
        outputs = list(output_dir.glob("*.mp4"))
        if current == idle_height and len(outputs) == 1 and outputs[0].stat().st_size > 1024:
            break
        time.sleep(0.05)
    else:
        raise AssertionError("stop/save did not finish within 40 seconds")

    assert progress_seen is True
    assert finalizing_center == ball_center, (
        f"main control jumped while saving: {ball_center} -> {finalizing_center}"
    )
    assert len(outputs) == 1
    assert outputs[0].stat().st_size > 1024
    assert shell.poll() is None

    idle_after_save = window.rectangle()
    assert (
        (idle_after_save.left + idle_after_save.right) // 2,
        (idle_after_save.top + idle_after_save.bottom) // 2,
    ) == ball_center
    window.close()
    _wait_pid_exit(pid)
    shell.wait(timeout=10)
    assert shell.returncode == 0
