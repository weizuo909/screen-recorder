# -*- coding: utf-8 -*-
"""
屏幕标注层
- 画笔 / 原位文字（无弹窗，可拖动与缩放）/ 箭头 / 方框
- 标注模式下护盾拦截鼠标，不干扰桌面
"""

from __future__ import annotations

import ctypes
import math
import tkinter as tk
from ctypes import wintypes
from typing import Any, Callable, Dict, List, Optional, Tuple

CHROMA = "#000001"
ANNOTATOR_BUILD_REVISION = "20260717-ime-toplevel-repin-v1"

# Windows IME：组合/候选窗口贴到光标
CFS_POINT = 0x0002
CFS_CANDIDATEPOS = 0x0040
CFS_FORCE_POSITION = 0x0020


class _POINT(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]


class _RECT(ctypes.Structure):
    _fields_ = [
        ("left", wintypes.LONG),
        ("top", wintypes.LONG),
        ("right", wintypes.LONG),
        ("bottom", wintypes.LONG),
    ]


class _COMPOSITIONFORM(ctypes.Structure):
    _fields_ = [
        ("dwStyle", wintypes.DWORD),
        ("ptCurrentPos", _POINT),
        ("rcArea", _RECT),
    ]


class _CANDIDATEFORM(ctypes.Structure):
    _fields_ = [
        ("dwIndex", wintypes.DWORD),
        ("dwStyle", wintypes.DWORD),
        ("ptCurrentPos", _POINT),
        ("rcArea", _RECT),
    ]


_HIMC = wintypes.HANDLE
_IMM32 = ctypes.WinDLL("imm32", use_last_error=True)
_IMM32.ImmGetContext.argtypes = [wintypes.HWND]
_IMM32.ImmGetContext.restype = _HIMC
_IMM32.ImmReleaseContext.argtypes = [wintypes.HWND, _HIMC]
_IMM32.ImmReleaseContext.restype = wintypes.BOOL
_IMM32.ImmSetCompositionWindow.argtypes = [
    _HIMC,
    ctypes.POINTER(_COMPOSITIONFORM),
]
_IMM32.ImmSetCompositionWindow.restype = wintypes.BOOL
_IMM32.ImmSetCandidateWindow.argtypes = [
    _HIMC,
    ctypes.POINTER(_CANDIDATEFORM),
]
_IMM32.ImmSetCandidateWindow.restype = wintypes.BOOL
_IMM32.ImmGetCompositionStringW.argtypes = [
    _HIMC,
    wintypes.DWORD,
    wintypes.LPVOID,
    wintypes.DWORD,
]
_IMM32.ImmGetCompositionStringW.restype = wintypes.LONG


def _set_ime_position(hwnd: int, x: int, y: int, line_h: int = 24) -> bool:
    """把输入法组合/候选窗口钉到 HWND 客户区坐标 (x,y)。坐标必须稳定，勿随字长变化。"""
    if not hwnd:
        return False
    try:
        himc = _IMM32.ImmGetContext(wintypes.HWND(hwnd))
        if not himc:
            return False
        try:
            cx, cy = int(x), int(y)
            lh = max(16, int(line_h))
            form = _COMPOSITIONFORM()
            form.dwStyle = CFS_FORCE_POSITION
            form.ptCurrentPos.x = cx
            form.ptCurrentPos.y = cy
            # 限定组合区，避免部分 IME 自行乱漂
            form.rcArea.left = 0
            form.rcArea.top = 0
            form.rcArea.right = max(32, cx + 8)
            form.rcArea.bottom = max(lh + 4, cy + lh + 4)
            composition_ok = bool(
                _IMM32.ImmSetCompositionWindow(himc, ctypes.byref(form))
            )

            cand = _CANDIDATEFORM()
            cand.dwIndex = 0
            cand.dwStyle = CFS_CANDIDATEPOS
            cand.ptCurrentPos.x = cx
            cand.ptCurrentPos.y = cy + lh
            cand.rcArea.left = 0
            cand.rcArea.top = 0
            cand.rcArea.right = 0
            cand.rcArea.bottom = 0
            candidate_ok = bool(
                _IMM32.ImmSetCandidateWindow(himc, ctypes.byref(cand))
            )
            return composition_ok and candidate_ok
        finally:
            _IMM32.ImmReleaseContext(wintypes.HWND(hwnd), himc)
    except Exception:
        return False

PEN_COLORS = [
    "#EF4444",
    "#F59E0B",
    "#22C55E",
    "#38BDF8",
    "#E879F9",
    "#F8FAFC",
]

# pen | text | arrow | rect
MODES = ("pen", "text", "arrow", "rect")


class AnnotatorOverlay:
    def __init__(
        self,
        master: tk.Misc,
        scale: float = 1.0,
        avoid_rects_provider: Optional[Callable[[], List[Tuple[int, int, int, int]]]] = None,
    ):
        self.master = master
        self.scale = max(1.0, scale)
        self.avoid_rects_provider = avoid_rects_provider
        self._closed = False
        self._mode: Optional[str] = None
        self.color = PEN_COLORS[0]
        self.width = max(3, int(round(3.5 * self.scale)))
        self._default_font = max(16, int(round(18 * self.scale)))
        self._undo_stack: List[List[int]] = []
        self._stroke_ids: List[int] = []

        # 交互状态
        self._drawing = False
        self._last_xy: Optional[Tuple[int, int]] = None
        self._shape_id: Optional[int] = None  # 预览 arrow/rect
        self._shape_start: Optional[Tuple[int, int]] = None

        # 文字对象：可编辑 / 拖动 / 缩放
        self._texts: Dict[int, Dict[str, Any]] = {}  # oid -> meta
        self._next_oid = 1
        self._active_oid: Optional[int] = None  # 正在输入
        self._selected_oid: Optional[int] = None  # 选中（可拖/缩放）
        self._drag_kind: Optional[str] = None  # move | scale
        self._drag_origin: Optional[Tuple[int, int]] = None
        self._drag_meta: Optional[Dict[str, Any]] = None
        self._cursor_id: Optional[int] = None
        self._cursor_on = True
        self._blink_after: Optional[str] = None
        self._ime_win: Optional[tk.Toplevel] = None  # 承接输入法的隐形输入控件
        self._ime_entry: Optional[tk.Entry] = None
        self._ime_var: Optional[tk.StringVar] = None
        self._edit_backup: Optional[Dict[str, Any]] = None  # 再编辑时的还原快照
        self._ime_pos_job: Optional[str] = None
        self._ime_start_jobs: List[str] = []

        try:
            sw = int(master.winfo_screenwidth())
            sh = int(master.winfo_screenheight())
        except Exception:
            sw, sh = 1920, 1080
        self.sw, self.sh = sw, sh

        # 绘图层
        self.win = tk.Toplevel(master)
        self.win.title("屏幕标注-绘制")
        self.win.overrideredirect(True)
        self.win.attributes("-topmost", True)
        try:
            self.win.wm_attributes("-transparentcolor", CHROMA)
        except Exception:
            pass
        self.win.configure(bg=CHROMA)
        self.win.geometry(f"{sw}x{sh}+0+0")
        self.canvas = tk.Canvas(
            self.win, width=sw, height=sh, bg=CHROMA, highlightthickness=0, bd=0, cursor="arrow"
        )
        self.canvas.pack(fill="both", expand=True)

        # 护盾
        self.shield = tk.Toplevel(master)
        self.shield.title("屏幕标注-护盾")
        self.shield.overrideredirect(True)
        self.shield.attributes("-topmost", True)
        try:
            self.shield.attributes("-alpha", 0.01)
        except Exception:
            pass
        self.shield.configure(bg="#808080")
        self.shield.geometry(f"{sw}x{sh}+0+0")
        self.shield.withdraw()

        self.shield.bind("<ButtonPress-1>", self._on_down)
        self.shield.bind("<Double-Button-1>", self._on_double)
        self.shield.bind("<B1-Motion>", self._on_move)
        self.shield.bind("<ButtonRelease-1>", self._on_up)
        self.shield.bind("<Button-3>", lambda e: "break")
        self.shield.bind("<MouseWheel>", lambda e: "break")
        # 键盘：原位打字（护盾兜底；正式输入走 IME Entry）
        self.shield.bind("<Key>", self._on_key)
        self.shield.bind("<KeyPress>", self._on_key)
        self.shield.bind("<BackSpace>", self._on_backspace)
        self.shield.bind("<Delete>", self._on_delete_key)
        self.shield.bind("<Return>", self._on_return)
        self.shield.bind("<KP_Enter>", self._on_return)
        self.shield.bind("<Escape>", self._on_escape)

        try:
            master.lift()
            master.attributes("-topmost", True)
        except Exception:
            pass
        self.win.protocol("WM_DELETE_WINDOW", self.close)
        self.shield.protocol("WM_DELETE_WINDOW", lambda: None)

    # ------------------------------------------------------------------ public
    def set_color(self, color: str) -> None:
        if color:
            self.color = color
            if self._ime_entry is not None:
                try:
                    self._ime_entry.configure(fg=color, insertbackground=color)
                except Exception:
                    pass
            if self._active_oid is not None:
                self._refresh_text_item(self._active_oid)

    def set_mode(self, mode: Optional[str]) -> None:
        if self._closed:
            return
        self._finish_text_edit(commit=True)
        self._clear_selection()
        self._mode = mode if mode in MODES else None
        self._drawing = False
        self._last_xy = None
        self._cancel_shape_preview()

        if self._mode:
            self._show_shield(True)
            cursors = {
                "pen": "crosshair",
                "text": "xterm",
                "arrow": "crosshair",
                "rect": "crosshair",
            }
            try:
                self.shield.config(cursor=cursors.get(self._mode, "arrow"))
            except Exception:
                pass
            try:
                self.shield.focus_force()
            except Exception:
                pass
        else:
            self._show_shield(False)
        self._lift_controls()

    def mode(self) -> Optional[str]:
        return self._mode if not self._closed else None

    def set_pen(self, color: Optional[str], active: bool) -> None:
        if color:
            self.color = color
        self.set_mode("pen" if active else None)

    def is_pen_active(self) -> bool:
        return self._mode == "pen" and not self._closed

    def undo(self) -> None:
        self._finish_text_edit(commit=True)
        self._clear_selection()
        if self._stroke_ids:
            for i in self._stroke_ids:
                try:
                    self.canvas.delete(i)
                except Exception:
                    pass
            self._stroke_ids = []
            return
        if not self._undo_stack:
            return
        ids = self._undo_stack.pop()
        for i in ids:
            try:
                self.canvas.delete(i)
            except Exception:
                pass
            # 若是文字对象
            for oid, meta in list(self._texts.items()):
                if meta.get("item") == i:
                    self._delete_text_object(oid)

    def clear(self) -> None:
        self._finish_text_edit(commit=False)
        self._close_ime_entry()
        self._clear_selection()
        self.canvas.delete("all")
        self._undo_stack.clear()
        self._stroke_ids = []
        self._texts.clear()
        self._shape_id = None
        self._cursor_id = None

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._mode = None
        self._close_ime_entry()
        self._stop_blink()
        try:
            self.shield.destroy()
        except Exception:
            pass
        try:
            self.win.destroy()
        except Exception:
            pass

    def is_alive(self) -> bool:
        if self._closed:
            return False
        try:
            return bool(self.win.winfo_exists())
        except Exception:
            return False

    # ------------------------------------------------------------------ shield
    def _show_shield(self, on: bool) -> None:
        try:
            if on:
                self.win.attributes("-topmost", True)
                self.shield.deiconify()
                self.shield.attributes("-topmost", True)
                self.shield.lift()
                self._lift_controls()
            else:
                self.shield.withdraw()
                self._lift_controls()
        except Exception:
            pass

    def _lift_controls(self) -> None:
        try:
            self.master.lift()
            self.master.attributes("-topmost", True)
        except Exception:
            pass
        # 文字编辑中：控件置顶后把焦点还回 IME Entry，否则 BackSpace/输入会失效
        if self._active_oid is not None and self._ime_entry is not None:
            try:
                if self._ime_win is not None:
                    self._ime_win.lift()
                self._ime_entry.focus_force()
            except Exception:
                pass

    def _in_avoid(self, x: int, y: int) -> bool:
        if not self.avoid_rects_provider:
            return False
        try:
            for l, t, r, b in self.avoid_rects_provider() or []:
                if l <= x <= r and t <= y <= b:
                    return True
        except Exception:
            pass
        return False

    def _xy(self, event) -> Tuple[int, int]:
        return int(event.x_root), int(event.y_root)

    # ------------------------------------------------------------------ pointer
    def _on_down(self, event):
        x, y = self._xy(event)
        if self._in_avoid(x, y):
            self._lift_controls()
            return "break"

        # 优先：点选已有文字 / 缩放手柄 / 删除按钮
        hit = self._hit_text_ui(x, y)
        if hit:
            oid, kind = hit
            if self._active_oid is not None and self._active_oid != oid:
                self._finish_text_edit(commit=True)

            # 点 ✕：删除该文字对象
            if kind == "delete":
                self._finish_text_edit(commit=True)
                self._delete_text_object(oid)
                self._clear_selection()
                try:
                    self.shield.focus_force()
                except Exception:
                    pass
                return "break"

            # 单击选中；拖动/缩放由 move|scale 处理
            self._select_text(oid)
            if kind in ("move", "scale"):
                self._drag_kind = kind
                self._drag_origin = (x, y)
                meta = self._texts[oid]
                self._drag_meta = {
                    "x": meta["x"],
                    "y": meta["y"],
                    "fs": meta["fs"],
                    "ox": x,
                    "oy": y,
                }
            try:
                self.shield.focus_force()
            except Exception:
                pass
            return "break"

        # 新操作前结束编辑
        if self._active_oid is not None:
            self._finish_text_edit(commit=True)

        if self._mode == "pen":
            self._clear_selection()
            self._drawing = True
            self._last_xy = (x, y)
            self._stroke_ids = []
        elif self._mode == "text":
            self._clear_selection()
            self._start_text_at(x, y)
        elif self._mode in ("arrow", "rect"):
            self._clear_selection()
            self._drawing = True
            self._shape_start = (x, y)
            self._cancel_shape_preview()
        else:
            self._clear_selection()
        return "break"

    def _on_double(self, event):
        """双击已有文字：重新进入编辑。"""
        x, y = self._xy(event)
        if self._in_avoid(x, y):
            self._lift_controls()
            return "break"

        hit = self._hit_text_ui(x, y)
        if not hit:
            return "break"
        oid, kind = hit
        if kind == "delete" or kind == "scale":
            return "break"

        # 取消可能因双击前序单击产生的拖动状态
        self._drag_kind = None
        self._drag_origin = None
        self._drag_meta = None
        self._begin_edit_text(oid)
        return "break"

    def _on_move(self, event):
        x, y = self._xy(event)

        # 拖动 / 缩放文字
        if self._drag_kind and self._selected_oid is not None and self._drag_meta:
            oid = self._selected_oid
            meta = self._texts.get(oid)
            if not meta:
                return "break"
            dx = x - self._drag_meta["ox"]
            dy = y - self._drag_meta["oy"]
            if self._drag_kind == "move":
                meta["x"] = self._drag_meta["x"] + dx
                meta["y"] = self._drag_meta["y"] + dy
                self._refresh_text_item(oid)
                self._draw_handles(oid)
            elif self._drag_kind == "scale":
                # 右下拖：按对角位移改字号
                delta = int((dx + dy) * 0.35)
                meta["fs"] = max(10, min(120, int(self._drag_meta["fs"] + delta)))
                self._refresh_text_item(oid)
                self._draw_handles(oid)
            return "break"

        if not self._drawing:
            return "break"

        if self._mode == "pen" and self._last_xy is not None:
            x0, y0 = self._last_xy
            if abs(x - x0) + abs(y - y0) >= 1:
                item = self.canvas.create_line(
                    x0, y0, x, y,
                    fill=self.color, width=self.width,
                    capstyle=tk.ROUND, joinstyle=tk.ROUND, smooth=True,
                )
                self._stroke_ids.append(item)
                self._last_xy = (x, y)
        elif self._mode in ("arrow", "rect") and self._shape_start:
            self._update_shape_preview(self._shape_start[0], self._shape_start[1], x, y)
        return "break"

    def _on_up(self, event):
        x, y = self._xy(event)

        if self._drag_kind:
            self._drag_kind = None
            self._drag_origin = None
            self._drag_meta = None
            return "break"

        if not self._drawing:
            return "break"

        if self._mode == "pen":
            self._drawing = False
            self._last_xy = None
            if self._stroke_ids:
                self._undo_stack.append(self._stroke_ids)
                self._stroke_ids = []
                self._trim_undo()
        elif self._mode in ("arrow", "rect") and self._shape_start:
            self._drawing = False
            x0, y0 = self._shape_start
            self._shape_start = None
            self._cancel_shape_preview()
            if abs(x - x0) + abs(y - y0) >= 4:
                if self._mode == "arrow":
                    ids = self._draw_arrow(x0, y0, x, y)
                else:
                    ids = self._draw_rect(x0, y0, x, y)
                self._undo_stack.append(ids)
                self._trim_undo()
        return "break"

    # ------------------------------------------------------------------ shapes
    def _cancel_shape_preview(self) -> None:
        if self._shape_id is not None:
            try:
                self.canvas.delete(self._shape_id)
            except Exception:
                pass
            # arrow preview may be multiple - use tag
            self.canvas.delete("shape_preview")
            self._shape_id = None

    def _update_shape_preview(self, x0: int, y0: int, x1: int, y1: int) -> None:
        self._cancel_shape_preview()
        if self._mode == "arrow":
            self._shape_id = self._draw_arrow(x0, y0, x1, y1, tag="shape_preview")[0]
        else:
            self._shape_id = self.canvas.create_rectangle(
                x0, y0, x1, y1,
                outline=self.color, width=max(2, self.width),
                tags=("shape_preview",),
            )

    def _draw_arrow(self, x0: int, y0: int, x1: int, y1: int, tag: str = "") -> List[int]:
        tags = (tag,) if tag else ()
        w = max(2, self.width)
        line = self.canvas.create_line(
            x0, y0, x1, y1,
            fill=self.color, width=w,
            capstyle=tk.ROUND, tags=tags,
        )
        # 箭头头部
        ang = math.atan2(y1 - y0, x1 - x0)
        head = max(10, int(12 * self.scale + w * 1.5))
        a1 = ang + math.pi * 0.82
        a2 = ang - math.pi * 0.82
        p1 = (x1 + head * math.cos(a1), y1 + head * math.sin(a1))
        p2 = (x1 + head * math.cos(a2), y1 + head * math.sin(a2))
        head_id = self.canvas.create_polygon(
            x1, y1, p1[0], p1[1], p2[0], p2[1],
            fill=self.color, outline=self.color, tags=tags,
        )
        return [line, head_id]

    def _draw_rect(self, x0: int, y0: int, x1: int, y1: int) -> List[int]:
        rid = self.canvas.create_rectangle(
            x0, y0, x1, y1,
            outline=self.color, width=max(2, self.width),
        )
        return [rid]

    # ------------------------------------------------------------------ text objects + IME
    def _ime_hwnd(self) -> int:
        """Tk 把输入法上下文和插入符坐标维护在顶层 HWND 上。"""
        w = self._ime_win
        if w is None:
            return 0
        try:
            w.update_idletasks()
            return int(w.winfo_id())
        except Exception:
            return 0

    def _start_text_at(self, x: int, y: int) -> None:
        """新建空白文字并进入编辑。"""
        self._close_ime_entry()
        oid = self._next_oid
        self._next_oid += 1
        fs = self._default_font
        ox = max(0, min(int(x), self.sw - 40))
        oy = max(0, min(int(y), self.sh - 40))

        item = self.canvas.create_text(
            ox, oy, text="", fill=self.color,
            font=("Microsoft YaHei UI", fs, "bold"),
            anchor="nw",
            tags=(f"text_{oid}",),
        )
        self._texts[oid] = {
            "item": item,
            "x": ox,
            "y": oy,
            "text": "",
            "fs": fs,
            "color": self.color,
            "handles": [],
        }
        self._undo_stack.append([item])
        self._trim_undo()
        self._begin_edit_text(oid)

    def _begin_edit_text(self, oid: int) -> None:
        """
        进入/重新进入文字编辑。
        纯文字：画面上只有字体 + 闪烁光标，无背景框。
        用固定位置的透明 Entry 承接系统输入法；Imm 钉死客户区 (2,2)。
        """
        meta = self._texts.get(oid)
        if not meta:
            return
        if self._active_oid is not None and self._active_oid != oid:
            self._finish_text_edit(commit=True)
            meta = self._texts.get(oid)
            if not meta:
                return

        self._close_ime_entry()
        self._clear_selection()  # 编辑中不画选中框/手柄
        self._active_oid = oid
        self._selected_oid = None

        fs = int(meta.get("fs") or self._default_font)
        ox = int(meta["x"])
        oy = int(meta["y"])
        initial = str(meta.get("text") or "")
        color = meta.get("color") or self.color
        # 再编辑取消时还原
        self._edit_backup = {
            "oid": oid,
            "text": initial,
            "color": color,
            "fs": fs,
            "x": ox,
            "y": oy,
        }

        # 极窄固定宿主：系统插入符夹在落点附近，候选框不随长文右移
        line_h = max(28, int(fs * 1.35) + 6)
        host_w = max(28, min(48, int(fs * 1.5)))
        self._ime_origin = (ox, oy)
        self._ime_fs = fs
        self._ime_h = line_h

        ime = tk.Toplevel(self.master)
        self._ime_win = ime
        ime.overrideredirect(True)
        ime.attributes("-topmost", True)
        try:
            ime.attributes("-alpha", 0.0)  # 完全不可见
        except Exception:
            pass
        ime.configure(bg="#010101")
        # geometry 只设这一次，之后绝对禁止改
        ime.geometry(f"{host_w}x{line_h}+{ox}+{oy}")

        var = tk.StringVar(value=initial)
        self._ime_var = var
        entry = tk.Entry(
            ime,
            textvariable=var,
            font=("Microsoft YaHei UI", max(8, fs // 2), "bold"),
            fg="#010101",
            bg="#010101",
            insertbackground="#010101",
            insertwidth=0,  # 不显示 Entry 自带光标，只用画布闪烁光标
            relief="flat",
            borderwidth=0,
            highlightthickness=0,
            exportselection=0,
        )
        entry.pack(fill="both", expand=True)
        self._ime_entry = entry

        def sync_canvas(*_a):
            if self._active_oid is None:
                return
            m = self._texts.get(self._active_oid)
            if not m:
                return
            confirmed = var.get()
            composing = self._read_composition_string()
            display = confirmed + (composing or "")
            m["text"] = confirmed
            m["color"] = self.color
            try:
                self.canvas.itemconfigure(
                    m["item"],
                    text=display,
                    fill=self.color,
                    font=("Microsoft YaHei UI", int(m["fs"]), "bold"),
                    state="normal",
                )
                self.canvas.coords(m["item"], m["x"], m["y"])
            except Exception:
                pass
            self._cursor_on = True
            self._draw_cursor(self._active_oid)
            # 绝不在此处改 Imm / geometry —— 漂移的根源

        var.trace_add("write", sync_canvas)
        def on_key_release(_event):
            sync_canvas()
            # Tk 会在 Entry 插入符变化时重写组合窗位置；组字启动后立即
            # 校正一次，再延迟校正一次，覆盖现代输入法的异步更新。
            self._pin_ime_fixed()
            self._schedule_ime_pin(30)

        entry.bind("<KeyRelease>", on_key_release)
        # 不在此强制 break 拦截 BackSpace/Delete，以免破坏中文组字；由护盾兜底 + 默认 Entry 行为处理
        entry.bind("<Return>", lambda e: (self._finish_text_edit(True), "break")[-1])
        entry.bind("<KP_Enter>", lambda e: (self._finish_text_edit(True), "break")[-1])
        entry.bind("<Escape>", lambda e: (self._finish_text_edit(False), "break")[-1])

        def focus_and_pin_once():
            try:
                entry.focus_force()
                # 光标移到末尾，便于续写 / 回退
                entry.icursor(tk.END)
            except Exception:
                pass
            self._pin_ime_fixed()

        # 先刷一帧已有文字 + 光标
        try:
            self.canvas.itemconfigure(
                meta["item"],
                text=initial,
                fill=color,
                font=("Microsoft YaHei UI", fs, "bold"),
                state="normal",
            )
            self.canvas.coords(meta["item"], ox, oy)
        except Exception:
            pass

        ime.lift()
        entry.focus_force()
        try:
            entry.icursor(tk.END)
        except Exception:
            pass
        # 仅启动时钉固定点；再补一次给晚创建的 IME 上下文（坐标相同，不会漂）
        self._ime_start_jobs = [
            ime.after(15, focus_and_pin_once),
            ime.after(120, self._pin_ime_fixed),
        ]
        self._start_blink()
        self._draw_cursor(oid)
        self._lift_controls()

    def _delete_char_before_cursor(self) -> bool:
        """删除光标前一字符（或选区）。组字中返回 False，交给 IME。"""
        if self._read_composition_string():
            return False
        entry = self._ime_entry
        if entry is None and self._ime_var is not None:
            s = self._ime_var.get()
            if s:
                self._ime_var.set(s[:-1])
                return True
            return False
        if entry is None:
            return False
        try:
            if entry.selection_present():
                entry.delete(tk.SEL_FIRST, tk.SEL_LAST)
                return True
            pos = int(entry.index(tk.INSERT))
            if pos > 0:
                entry.delete(pos - 1)
                return True
        except Exception:
            if self._ime_var is not None:
                s = self._ime_var.get()
                if s:
                    self._ime_var.set(s[:-1])
                    return True
        return False

    def _delete_char_after_cursor(self) -> bool:
        """删除光标后一字符（或选区）。组字中返回 False。"""
        if self._read_composition_string():
            return False
        entry = self._ime_entry
        if entry is None:
            return False
        try:
            if entry.selection_present():
                entry.delete(tk.SEL_FIRST, tk.SEL_LAST)
                return True
            pos = int(entry.index(tk.INSERT))
            end = int(entry.index(tk.END))
            if pos < end:
                entry.delete(pos)
                return True
        except Exception:
            pass
        return False

    def _read_composition_string(self) -> str:
        """读取正在组字的串（未上屏），画布预览用。"""
        hwnd = self._ime_hwnd()
        if not hwnd:
            return ""
        try:
            himc = _IMM32.ImmGetContext(wintypes.HWND(hwnd))
            if not himc:
                return ""
            try:
                GCS_COMPSTR = 0x0008
                n = _IMM32.ImmGetCompositionStringW(himc, GCS_COMPSTR, None, 0)
                if n is None or n <= 0:
                    return ""
                buf = ctypes.create_unicode_buffer(n // 2 + 2)
                _IMM32.ImmGetCompositionStringW(himc, GCS_COMPSTR, buf, n)
                return buf.value or ""
            finally:
                _IMM32.ImmReleaseContext(wintypes.HWND(hwnd), himc)
        except Exception:
            return ""

    def _pin_ime_fixed(self) -> bool:
        """
        只钉客户区固定点 (2,2)，与文字长度无关。
        宿主窗口不动，坐标不变 —— 候选框稳定在落点附近。
        """
        if self._ime_win is None:
            return False
        hwnd = self._ime_hwnd()
        if not hwnd:
            return False
        line_h = int(getattr(self, "_ime_h", 28))
        try:
            return _set_ime_position(hwnd, 2, 2, line_h)
        except Exception:
            return False

    def _schedule_ime_pin(self, delay_ms: int = 30) -> None:
        """合并短时间内的重钉请求，避免遗留回调操作已销毁的输入窗。"""
        if self._ime_win is None:
            return
        if self._ime_pos_job is not None:
            try:
                self.master.after_cancel(self._ime_pos_job)
            except Exception:
                pass
            self._ime_pos_job = None

        def repin() -> None:
            self._ime_pos_job = None
            self._pin_ime_fixed()

        try:
            self._ime_pos_job = self.master.after(max(0, int(delay_ms)), repin)
        except Exception:
            self._ime_pos_job = None

    def _close_ime_entry(self) -> None:
        if getattr(self, "_ime_pos_job", None) is not None:
            try:
                self.master.after_cancel(self._ime_pos_job)
            except Exception:
                pass
            self._ime_pos_job = None
        win = self._ime_win
        if win is not None:
            for job in self._ime_start_jobs:
                try:
                    win.after_cancel(job)
                except Exception:
                    pass
        self._ime_start_jobs = []
        self._ime_win = None
        self._ime_entry = None
        self._ime_var = None
        self._ime_origin = None
        if win is not None:
            try:
                win.destroy()
            except Exception:
                pass

    def _refresh_text_item(self, oid: int) -> None:
        meta = self._texts.get(oid)
        if not meta:
            return
        try:
            self.canvas.itemconfigure(
                meta["item"],
                text=meta["text"],
                fill=meta.get("color", self.color),
                font=("Microsoft YaHei UI", int(meta["fs"]), "bold"),
                state="normal",
            )
            self.canvas.coords(meta["item"], meta["x"], meta["y"])
        except Exception:
            pass
        if self._active_oid == oid:
            self._draw_cursor(oid)

    def _draw_cursor(self, oid: int) -> None:
        """画布上的闪烁输入光标（无背景）。"""
        meta = self._texts.get(oid)
        if not meta:
            return
        if self._cursor_id is not None:
            try:
                self.canvas.delete(self._cursor_id)
            except Exception:
                pass
            self._cursor_id = None
        if self._active_oid != oid:
            return
        if not self._cursor_on:
            return
        fs = int(meta["fs"])
        try:
            bbox = self.canvas.bbox(meta["item"])
        except Exception:
            bbox = None
        if bbox:
            cx = bbox[2] + 1
            cy0, cy1 = bbox[1], bbox[3]
            if cy1 - cy0 < 4:
                cy0, cy1 = meta["y"], meta["y"] + int(fs * 1.2)
        else:
            cx = meta["x"]
            cy0, cy1 = meta["y"], meta["y"] + int(fs * 1.2)
        self._cursor_id = self.canvas.create_line(
            cx, cy0, cx, cy1,
            fill=meta.get("color", self.color),
            width=max(1, fs // 12),
        )

    def _start_blink(self) -> None:
        self._stop_blink()
        self._cursor_on = True

        def tick():
            if self._closed or self._active_oid is None:
                self._stop_blink()
                return
            self._cursor_on = not self._cursor_on
            self._draw_cursor(self._active_oid)
            try:
                self._blink_after = self.master.after(530, tick)
            except Exception:
                pass

        try:
            self._blink_after = self.master.after(530, tick)
        except Exception:
            pass

    def _stop_blink(self) -> None:
        if self._blink_after is not None:
            try:
                self.master.after_cancel(self._blink_after)
            except Exception:
                pass
            self._blink_after = None
        if self._cursor_id is not None:
            try:
                self.canvas.delete(self._cursor_id)
            except Exception:
                pass
            self._cursor_id = None

    def _finish_text_edit(self, commit: bool = True) -> None:
        oid = self._active_oid
        backup = self._edit_backup
        self._edit_backup = None
        if oid is None:
            self._close_ime_entry()
            return
        if commit and self._ime_var is not None and oid in self._texts:
            try:
                self._texts[oid]["text"] = self._ime_var.get()
            except Exception:
                pass
        self._close_ime_entry()
        self._stop_blink()
        meta = self._texts.get(oid)
        self._active_oid = None
        if not meta:
            return

        # Esc 取消：若有备份则还原（再编辑场景），否则丢弃
        if not commit:
            if backup and backup.get("oid") == oid and str(backup.get("text") or "").strip():
                meta["text"] = backup["text"]
                meta["color"] = backup.get("color", meta.get("color", self.color))
                meta["fs"] = backup.get("fs", meta.get("fs", self._default_font))
                meta["x"] = backup.get("x", meta["x"])
                meta["y"] = backup.get("y", meta["y"])
                self._refresh_text_item(oid)
                self._select_text(oid)
                try:
                    self.shield.focus_force()
                except Exception:
                    pass
                return
            self._delete_text_object(oid)
            self._clear_selection()
            return

        try:
            self.canvas.itemconfigure(meta["item"], state="normal")
        except Exception:
            pass
        self._refresh_text_item(oid)
        if not str(meta.get("text", "")).strip():
            self._delete_text_object(oid)
            self._clear_selection()
            return
        self._select_text(oid)
        try:
            self.shield.focus_force()
        except Exception:
            pass

    def _delete_text_object(self, oid: int) -> None:
        if self._active_oid == oid:
            self._close_ime_entry()
        meta = self._texts.pop(oid, None)
        if not meta:
            return
        try:
            self.canvas.delete(meta["item"])
        except Exception:
            pass
        for h in meta.get("handles") or []:
            try:
                self.canvas.delete(h)
            except Exception:
                pass
        if self._selected_oid == oid:
            self._selected_oid = None
        if self._active_oid == oid:
            self._active_oid = None

    def _clear_selection(self) -> None:
        oid = self._selected_oid
        if oid is not None and oid in self._texts:
            for h in self._texts[oid].get("handles") or []:
                try:
                    self.canvas.delete(h)
                except Exception:
                    pass
            self._texts[oid]["handles"] = []
            self._texts[oid]["handle_box"] = None
            self._texts[oid]["delete_box"] = None
        self._selected_oid = None
        self._drag_kind = None
        self._drag_origin = None
        self._drag_meta = None

    def _select_text(self, oid: int) -> None:
        self._clear_selection()
        if oid not in self._texts:
            return
        self._selected_oid = oid
        self._draw_handles(oid)

    def _draw_handles(self, oid: int) -> None:
        meta = self._texts.get(oid)
        if not meta:
            return
        for h in meta.get("handles") or []:
            try:
                self.canvas.delete(h)
            except Exception:
                pass
        try:
            bbox = self.canvas.bbox(meta["item"])
        except Exception:
            bbox = None
        if not bbox:
            meta["handles"] = []
            meta["handle_box"] = None
            meta["delete_box"] = None
            return
        x1, y1, x2, y2 = bbox
        pad = 4
        x1, y1, x2, y2 = x1 - pad, y1 - pad, x2 + pad, y2 + pad
        border = self.canvas.create_rectangle(
            x1, y1, x2, y2, outline="#4285F4", width=1, dash=(3, 2)
        )
        hs = max(6, int(7 * self.scale))
        # 右下缩放点
        hx1, hy1 = x2 - hs, y2 - hs
        hx2, hy2 = x2 + hs, y2 + hs
        handle = self.canvas.create_rectangle(
            hx1, hy1, hx2, hy2, fill="#4285F4", outline="#FFFFFF", width=1
        )
        # 右上 ✕ 删除按钮
        r = max(8, int(9 * self.scale))
        cx, cy = x2, y1
        delete_bg = self.canvas.create_oval(
            cx - r, cy - r, cx + r, cy + r,
            fill="#EF4444", outline="#FFFFFF", width=1,
        )
        delete_lbl = self.canvas.create_text(
            cx, cy,
            text="✕",
            fill="#FFFFFF",
            font=("Microsoft YaHei UI", max(7, int(8 * self.scale)), "bold"),
            anchor="center",
        )
        meta["handles"] = [border, handle, delete_bg, delete_lbl]
        meta["handle_box"] = (hx1, hy1, hx2, hy2)
        meta["delete_box"] = (cx - r, cy - r, cx + r, cy + r)
        meta["bbox"] = (x1, y1, x2, y2)

    def _hit_text_ui(self, x: int, y: int) -> Optional[Tuple[int, str]]:
        # 优先删除按钮，再缩放手柄，再文字本体
        for oid, meta in self._texts.items():
            db = meta.get("delete_box")
            if db and db[0] <= x <= db[2] and db[1] <= y <= db[3]:
                return oid, "delete"
        for oid, meta in self._texts.items():
            hb = meta.get("handle_box")
            if hb and hb[0] <= x <= hb[2] and hb[1] <= y <= hb[3]:
                return oid, "scale"
        for oid, meta in self._texts.items():
            try:
                bbox = self.canvas.bbox(meta["item"])
            except Exception:
                bbox = meta.get("bbox")
            if not bbox:
                continue
            # 扩大命中：含选中框与 ✕ 附近
            pad = 10
            if bbox[0] - pad <= x <= bbox[2] + pad and bbox[1] - pad <= y <= bbox[3] + pad:
                return oid, "move"
            # 已选中时 bbox 含 padding，再试 meta["bbox"]
            mb = meta.get("bbox")
            if mb and mb[0] <= x <= mb[2] and mb[1] <= y <= mb[3]:
                return oid, "move"
        return None

    # ------------------------------------------------------------------ keyboard（主要交给 IME Entry；护盾上作兜底）
    def _on_key(self, event):
        if self._active_oid is not None and self._ime_entry is not None:
            try:
                self._ime_entry.focus_force()
            except Exception:
                pass
            # 不在此注入字符：中文 IME 必须由 Entry 直接收键，否则组字会坏
            return "break"
        if event.keysym == "Escape":
            self._clear_selection()
        return "break"

    def _on_backspace(self, event):
        """护盾收到 BackSpace：编辑中回退删字（对象删除请点 ✕）。"""
        if self._active_oid is not None:
            try:
                if self._ime_entry is not None:
                    self._ime_entry.focus_force()
            except Exception:
                pass
            # 组字中不强制处理，仅把焦点交还 Entry，让 IME 自己回退
            if self._read_composition_string():
                return "break"
            self._delete_char_before_cursor()
            return "break"
        return "break"

    def _on_delete_key(self, event):
        """Delete：编辑中删光标后字符；未编辑且已选中则删除该文字对象。"""
        if self._active_oid is not None:
            try:
                if self._ime_entry is not None:
                    self._ime_entry.focus_force()
            except Exception:
                pass
            if self._read_composition_string():
                return "break"
            self._delete_char_after_cursor()
            return "break"
        if self._selected_oid is not None:
            self._delete_text_object(self._selected_oid)
            self._clear_selection()
        return "break"

    def _on_return(self, event):
        if self._active_oid is not None:
            self._finish_text_edit(commit=True)
        return "break"

    def _on_escape(self, event):
        if self._active_oid is not None:
            self._finish_text_edit(commit=False)
        else:
            self._clear_selection()
        return "break"

    def _trim_undo(self) -> None:
        if len(self._undo_stack) > 80:
            self._undo_stack = self._undo_stack[-80:]
