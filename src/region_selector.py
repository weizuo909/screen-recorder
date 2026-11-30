# -*- coding: utf-8 -*-
"""全屏半透明覆盖层：拖拽选择录制区域。"""

from __future__ import annotations

import tkinter as tk
from typing import Callable, Optional, Tuple


class RegionSelector:
    """返回 (left, top, width, height)，取消时返回 None。"""

    def __init__(self, on_done: Callable[[Optional[Tuple[int, int, int, int]]], None]):
        self.on_done = on_done
        self.root = tk.Tk()
        self.root.title("选择录制区域")
        self.root.attributes("-fullscreen", True)
        self.root.attributes("-topmost", True)
        self.root.attributes("-alpha", 0.35)
        self.root.configure(bg="#000000")
        self.root.config(cursor="crosshair")

        self.canvas = tk.Canvas(self.root, bg="#000000", highlightthickness=0, cursor="crosshair")
        self.canvas.pack(fill="both", expand=True)

        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        self.canvas.create_text(
            sw // 2,
            48,
            text="拖拽选择区域 · Esc 取消 · 双击确认",
            fill="#FFFFFF",
            font=("Microsoft YaHei UI", 16, "bold"),
        )

        self.start_x = 0
        self.start_y = 0
        self.rect_id: Optional[int] = None
        self.selection: Optional[Tuple[int, int, int, int]] = None

        self.canvas.bind("<ButtonPress-1>", self._on_press)
        self.canvas.bind("<B1-Motion>", self._on_drag)
        self.canvas.bind("<ButtonRelease-1>", self._on_release)
        self.canvas.bind("<Double-Button-1>", self._on_confirm)
        self.root.bind("<Escape>", self._on_cancel)
        self.root.bind("<Return>", self._on_confirm)
        self.root.protocol("WM_DELETE_WINDOW", self._on_cancel)

        # 提示：Enter 确认
        self.hint_id = self.canvas.create_text(
            sw // 2,
            sh - 40,
            text="",
            fill="#7DD3FC",
            font=("Microsoft YaHei UI", 13),
        )

    def _on_press(self, event):
        self.start_x, self.start_y = event.x, event.y
        if self.rect_id is not None:
            self.canvas.delete(self.rect_id)
        self.rect_id = self.canvas.create_rectangle(
            self.start_x,
            self.start_y,
            self.start_x,
            self.start_y,
            outline="#38BDF8",
            width=2,
            fill="#0EA5E9",
            stipple="gray50",
        )

    def _on_drag(self, event):
        if self.rect_id is None:
            return
        self.canvas.coords(self.rect_id, self.start_x, self.start_y, event.x, event.y)
        x1, y1 = min(self.start_x, event.x), min(self.start_y, event.y)
        x2, y2 = max(self.start_x, event.x), max(self.start_y, event.y)
        w, h = x2 - x1, y2 - y1
        self.canvas.itemconfigure(self.hint_id, text=f"{w} × {h}  ·  松开后按 Enter 确认")

    def _on_release(self, event):
        x1, y1 = min(self.start_x, event.x), min(self.start_y, event.y)
        x2, y2 = max(self.start_x, event.x), max(self.start_y, event.y)
        w, h = x2 - x1, y2 - y1
        if w < 16 or h < 16:
            self.selection = None
            self.canvas.itemconfigure(self.hint_id, text="区域过小，请重新拖拽")
            return
        self.selection = (x1, y1, w, h)
        self.canvas.itemconfigure(self.hint_id, text=f"已选 {w} × {h}  ·  Enter/双击确认 · Esc 取消")

    def _finish(self, result: Optional[Tuple[int, int, int, int]]):
        try:
            self.root.destroy()
        except Exception:
            pass
        self.on_done(result)

    def _on_confirm(self, _event=None):
        if self.selection is None:
            return
        self._finish(self.selection)

    def _on_cancel(self, _event=None):
        self._finish(None)

    def run(self):
        self.root.mainloop()


def select_region() -> Optional[Tuple[int, int, int, int]]:
    """阻塞式选择区域。"""
    result: dict = {"v": None}

    def done(v):
        result["v"] = v

    RegionSelector(done).run()
    return result["v"]
