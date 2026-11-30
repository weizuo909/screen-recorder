# -*- coding: utf-8 -*-
"""Windows：将本程序窗口排除在屏幕捕获之外。"""

from __future__ import annotations

import ctypes
from typing import Iterable, Optional

# Windows 10 2004+ / Windows 11
WDA_NONE = 0x00000000
WDA_MONITOR = 0x00000001
WDA_EXCLUDEFROMCAPTURE = 0x00000011


def set_exclude_from_capture(hwnd: int, exclude: bool = True) -> bool:
    """
    设置窗口不被录屏/截图捕获（本机其他录屏工具的“从捕获中排除”）。
    返回是否调用成功。
    """
    if not hwnd:
        return False
    try:
        user32 = ctypes.windll.user32
        affinity = WDA_EXCLUDEFROMCAPTURE if exclude else WDA_NONE
        # BOOL SetWindowDisplayAffinity(HWND hWnd, DWORD dwAffinity)
        ok = user32.SetWindowDisplayAffinity(ctypes.c_void_p(hwnd), ctypes.c_uint(affinity))
        return bool(ok)
    except Exception:
        return False


def exclude_tk_window(widget, exclude: bool = True) -> bool:
    """对 Tk/CTk 窗口应用排除捕获。"""
    user32 = ctypes.windll.user32
    GA_ROOT = 2
    candidates = []

    # 1) 按窗口标题查找（对 CTk 最可靠）
    try:
        title = widget.title()
        if title:
            h = user32.FindWindowW(None, title)
            if h:
                candidates.append(int(h))
    except Exception:
        pass

    # 2) 从 winfo_id 向上追溯根窗口
    try:
        widget.update_idletasks()
        hwnd = int(widget.winfo_id())
        try:
            parent = user32.GetParent(hwnd)
            if parent:
                hwnd = parent
        except Exception:
            pass
        try:
            root = user32.GetAncestor(hwnd, GA_ROOT)
            if root:
                hwnd = int(root)
        except Exception:
            pass
        candidates.append(int(hwnd))
    except Exception:
        pass

    ok = False
    for h in candidates:
        if h and set_exclude_from_capture(h, exclude):
            ok = True
    return ok


def exclude_hwnds(hwnds: Iterable[int], exclude: bool = True) -> None:
    for h in hwnds:
        if h:
            set_exclude_from_capture(int(h), exclude)


def get_tk_hwnd(widget) -> Optional[int]:
    try:
        widget.update_idletasks()
        hwnd = int(widget.winfo_id())
        user32 = ctypes.windll.user32
        GA_ROOT = 2
        root = user32.GetAncestor(hwnd, GA_ROOT)
        return int(root or hwnd)
    except Exception:
        return None
