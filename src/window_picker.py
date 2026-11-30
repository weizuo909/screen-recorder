# -*- coding: utf-8 -*-
"""枚举可选窗口，供「选中应用」模式使用。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional, Tuple

import win32con
import win32gui
import win32process


@dataclass
class WindowInfo:
    hwnd: int
    title: str
    rect: Tuple[int, int, int, int]  # left, top, right, bottom
    pid: int

    @property
    def width(self) -> int:
        return max(0, self.rect[2] - self.rect[0])

    @property
    def height(self) -> int:
        return max(0, self.rect[3] - self.rect[1])

    @property
    def label(self) -> str:
        w, h = self.width, self.height
        t = self.title.strip() or "(无标题)"
        if len(t) > 56:
            t = t[:53] + "..."
        return f"{t}  [{w}×{h}]"


def _is_valid_window(hwnd: int) -> bool:
    if not win32gui.IsWindowVisible(hwnd):
        return False
    if win32gui.IsIconic(hwnd):
        return False
    title = win32gui.GetWindowText(hwnd)
    if not title or not title.strip():
        return False
    # 工具窗口 / 不可见样式过滤
    ex = win32gui.GetWindowLong(hwnd, win32con.GWL_EXSTYLE)
    if ex & win32con.WS_EX_TOOLWINDOW:
        return False
    # 必须有尺寸
    try:
        left, top, right, bottom = win32gui.GetWindowRect(hwnd)
    except Exception:
        return False
    if right - left < 32 or bottom - top < 32:
        return False
    return True


def list_windows(exclude_titles: Optional[List[str]] = None) -> List[WindowInfo]:
    exclude = set(exclude_titles or [])
    items: List[WindowInfo] = []

    def callback(hwnd, _):
        if not _is_valid_window(hwnd):
            return True
        title = win32gui.GetWindowText(hwnd)
        if any(x and x in title for x in exclude):
            return True
        try:
            rect = win32gui.GetWindowRect(hwnd)
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
        except Exception:
            return True
        items.append(WindowInfo(hwnd=hwnd, title=title, rect=rect, pid=pid))
        return True

    win32gui.EnumWindows(callback, None)
    # 前台窗口优先
    try:
        fg = win32gui.GetForegroundWindow()
        items.sort(key=lambda w: (0 if w.hwnd == fg else 1, w.title.lower()))
    except Exception:
        items.sort(key=lambda w: w.title.lower())
    return items


def get_window_rect(hwnd: int) -> Optional[Tuple[int, int, int, int]]:
    """返回 (left, top, width, height)，无效时 None。"""
    if not win32gui.IsWindow(hwnd):
        return None
    try:
        left, top, right, bottom = win32gui.GetWindowRect(hwnd)
    except Exception:
        return None
    w, h = right - left, bottom - top
    if w < 2 or h < 2:
        return None
    return left, top, w, h


def is_window_alive(hwnd: int) -> bool:
    try:
        return bool(win32gui.IsWindow(hwnd) and win32gui.IsWindowVisible(hwnd))
    except Exception:
        return False
