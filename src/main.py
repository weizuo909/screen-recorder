# -*- coding: utf-8 -*-
"""
屏幕录制工具 — 右下角悬浮球
高清宝珠图标（PIL，二值 alpha 零黑边）· 可见『停止并保存』控件 ·
主球锚点全屏四边拖动 · 保存阶段主球逐像素不跳 · 计时胶囊内真实音量竖条
"""

from __future__ import annotations

import ctypes
import json
import math
import os
import queue
import sys
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
from ctypes import wintypes
from pathlib import Path
from tkinter import filedialog, messagebox

from PIL import ImageTk

from annotator import PEN_COLORS, AnnotatorOverlay
from pearl_art import get_orb_image
from recorder import (
    APP_NAME,
    APP_VERSION,
    CaptureMode,
    RecorderConfig,
    ScreenRecorder,
    format_duration,
)
from win_exclude import exclude_tk_window, get_tk_hwnd, set_exclude_from_capture


def enable_dpi_awareness() -> None:
    try:
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        return
    except Exception:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
        return
    except Exception:
        pass
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


def get_dpi() -> int:
    try:
        dpi = int(ctypes.windll.user32.GetDpiForSystem())
        if dpi >= 72:
            return dpi
    except Exception:
        pass
    try:
        user32 = ctypes.windll.user32
        gdi32 = ctypes.windll.gdi32
        hdc = user32.GetDC(0)
        dpi = int(gdi32.GetDeviceCaps(hdc, 88))
        user32.ReleaseDC(0, hdc)
        if dpi >= 72:
            return dpi
    except Exception:
        pass
    return 96


def get_work_area() -> tuple[int, int, int, int]:
    try:
        rect = wintypes.RECT()
        ok = ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(rect), 0)
        if ok:
            return int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)
    except Exception:
        pass
    try:
        return 0, 0, int(ctypes.windll.user32.GetSystemMetrics(0)), int(ctypes.windll.user32.GetSystemMetrics(1))
    except Exception:
        return 0, 0, 1920, 1080


def get_cursor_pos() -> tuple[int, int]:
    try:
        pt = wintypes.POINT()
        ctypes.windll.user32.GetCursorPos(ctypes.byref(pt))
        return int(pt.x), int(pt.y)
    except Exception:
        return 0, 0


def set_window_pos(hwnd: int, x: int, y: int, w: int, h: int) -> None:
    if not hwnd:
        return
    try:
        ctypes.windll.user32.SetWindowPos(
            ctypes.c_void_p(hwnd), None, int(x), int(y), int(w), int(h), 0x0004 | 0x0010
        )
    except Exception:
        pass


def resource_path(*parts: str) -> Path:
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        base = Path(sys._MEIPASS)
    else:
        base = Path(__file__).resolve().parent
    return base.joinpath(*parts)


ASSETS = resource_path("assets")
LOGO_ICO = ASSETS / "logo.ico"
DEFAULT_SAVE = str(Path.home() / "Videos" / "ScreenRecords")
CONFIG_PATH = Path.home() / ".screen_recorder_tool.json"
PREFS_VERSION = 4
CHROMA = "#010101"
WIN_TITLE = APP_NAME
STOP_LABEL = "停止并保存"


def load_prefs() -> dict:
    try:
        if CONFIG_PATH.is_file():
            return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except Exception:
        pass
    return {}


def save_prefs(data: dict) -> None:
    try:
        CONFIG_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


class UiEventMailbox:
    """Thread-safe handoff into Tk's main thread."""

    def __init__(self) -> None:
        self._events: queue.Queue[tuple] = queue.Queue()
        self._lock = threading.Lock()
        self._accepting = True

    def post(self, kind: str, *payload) -> bool:
        with self._lock:
            if not self._accepting:
                return False
            self._events.put((kind, *payload))
            return True

    def drain(self, limit: int = 256) -> list[tuple]:
        drained: list[tuple] = []
        for _ in range(max(1, int(limit))):
            try:
                drained.append(self._events.get_nowait())
            except queue.Empty:
                break
        return drained

    def close(self) -> None:
        with self._lock:
            self._accepting = False
        self.drain()


class FloatingRecorder(tk.Tk):
    def __init__(self, dpi: int):
        super().__init__()
        self.dpi = dpi
        self.scale = max(1.0, dpi / 96.0)
        self.ball = max(44, int(round(40 * self.scale)))
        self.tool = max(28, int(round(26 * self.scale)))
        self.tool_gap = max(4, int(round(4 * self.scale)))
        self.margin = max(18, int(round(22 * self.scale)))
        self.drag_threshold = max(4, int(round(5 * self.scale)))

        self._font_cache: dict[tuple[str, int, str], tkfont.Font] = {}
        try:
            families = {str(name).casefold() for name in tkfont.families(self)}
        except Exception:
            families = set()
        self._font_family = "Microsoft YaHei UI" if "microsoft yahei ui" in families else "TkDefaultFont"
        self.timer_font_size = max(11, int(round(10 * self.scale)))
        self._stop_font_size = max(10, int(round(9 * self.scale)))
        self._progress_font_size = max(9, int(round(9 * self.scale)))
        self._menu_font_size = max(10, int(round(10 * self.scale)))
        self._small_font_size = max(9, int(round(9 * self.scale)))

        self._timer_h = self._text_linespace("timer") + max(8, int(round(6 * self.scale)))
        self._stop_h = self._text_linespace("stop") + max(8, int(round(7 * self.scale)))
        # 计时胶囊最小宽度：文字 + 左侧录制点 + 右侧三段音量竖条的预留空间
        self._timer_min_w = max(
            self.ball + 8,
            self.tool + 10,
            self._measure_text("timer", "‖ 00:00") + int(48 * self.scale),
        )
        self.panel_w = self._timer_min_w
        self._progress_h = max(28, int(round(28 * self.scale)))

        self._tool_ids = ["pen", "text", "arrow", "rect", "clear"]
        self._active_tool: str | None = None
        self._pen_color = PEN_COLORS[0]
        self._hit_map: list[tuple[str, int, int, int, int]] = []
        self._palette: tk.Toplevel | None = None
        self._photo_cache: dict = {}
        self._ball_item_id: int | None = None
        self._canvas_cursor = "arrow"

        self.prefs = load_prefs()
        self.recorder = ScreenRecorder(on_status=self._on_status)
        self._annotator: AnnotatorOverlay | None = None

        self._recording = False
        self._paused = False
        self._busy = False
        self._finalizing = False
        self._progress = 0.0
        self._progress_msg = ""
        self._elapsed = 0.0
        self._blink = False
        self._last_progress_draw = 0.0
        self._animation_frame = 0
        # 真实音量反馈（来自 RecorderStatus，经低频状态定时器送达）
        self._audio_enabled = False
        self._audio_available = False
        self._audio_level = 0.0

        self._anchor_x = 0
        self._anchor_y = 0
        self._win_x = 0
        self._win_y = 0
        self._ball_local: tuple[int, int] = (self.ball // 2, self.ball // 2)
        self._progress_above = False
        self._controls_below = False
        self._layout_sig: tuple | None = None

        self._mailbox = UiEventMailbox()
        self._closing = False
        self._destroyed = False
        self._exit_after_stop = False
        self._stop_thread: threading.Thread | None = None
        self._ui_pump_job: str | None = None
        self._animation_job: str | None = None
        self._stop_completion_job: str | None = None
        self._startup_jobs: list[str] = []

        self._drag_off_x = 0
        self._drag_off_y = 0
        self._dragging = False
        self._hwnd = 0
        self._click_armed = False
        self._last_toggle_ms = 0.0
        self._press_tool: str | None = None

        self._build_window()
        self._build_menu()
        self._place_initial()
        self._layout_and_draw(force=True)
        self._startup_jobs = [
            self.after(100, self._cache_hwnd_and_exclude),
            self.after(400, self._cache_hwnd_and_exclude),
        ]
        self._ui_pump_job = self.after(25, self._pump_ui_events)
        self._animation_job = self.after(90, self._animate_main_control)
        self.protocol("WM_DELETE_WINDOW", self._quit_app)

    def _has_live_tk(self) -> bool:
        return self.__dict__.get("tk") is not None and isinstance(self.__dict__.get("_font_cache"), dict)

    def _font_pixels(self, kind: str) -> int:
        defaults = {"timer": 11, "stop": 10, "progress": 9, "menu": 10, "small": 9}
        attr = "timer_font_size" if kind == "timer" else f"_{kind}_font_size"
        try:
            return max(1, int(self.__dict__.get(attr, defaults.get(kind, 10))))
        except Exception:
            return defaults.get(kind, 10)

    def _ui_font(self, kind: str, *, bold: bool | None = None) -> tkfont.Font:
        if not self._has_live_tk():
            raise RuntimeError("tk font requested before Tk initialization")
        size = self._font_pixels(kind)
        weight = "bold" if (kind in {"timer", "stop", "progress"} if bold is None else bold) else "normal"
        family = str(self.__dict__.get("_font_family") or "TkDefaultFont")
        key = (family, size, weight)
        cache = self.__dict__["_font_cache"]
        font = cache.get(key)
        if font is None:
            font = tkfont.Font(self, family=family, size=-size, weight=weight)
            cache[key] = font
        return font

    def _measure_text(self, kind: str, text: str) -> int:
        if self._has_live_tk():
            try:
                return int(self._ui_font(kind).measure(text))
            except Exception:
                pass
        px = self._font_pixels(kind)
        width = 0.0
        for char in str(text):
            code = ord(char)
            if char.isspace():
                width += px * 0.38
            elif code < 128:
                width += px * (0.72 if char in "%‖" else 0.58)
            else:
                width += px * 1.08
        return int(math.ceil(width)) + 2

    def _text_linespace(self, kind: str) -> int:
        if self._has_live_tk():
            try:
                return int(self._ui_font(kind).metrics("linespace"))
            except Exception:
                pass
        return int(math.ceil(self._font_pixels(kind) * 1.32)) + 2

    def _tools_height(self) -> int:
        if not self._recording or self._finalizing:
            return 0
        n = len(self._tool_ids)
        return n * self.tool + max(0, n - 1) * self.tool_gap + self.tool_gap

    def _stop_pill_width(self) -> int:
        linespace = self._text_linespace("stop")
        square = max(8, int(round(linespace * 0.48)))
        if square % 2:
            square += 1
        scale = float(self.__dict__.get("scale", 1.0))
        pad_x = max(9, int(round(9 * scale)))
        gap = max(6, int(round(6 * scale)))
        return pad_x * 2 + square + gap + self._measure_text("stop", STOP_LABEL)

    def _progress_area_height(self) -> int:
        scale = float(self.__dict__.get("scale", 1.0))
        gap = max(3, int(3 * scale))
        bar_h = max(8, int(8 * scale))
        text_h = self._text_linespace("progress") + max(5, int(5 * scale))
        return gap + bar_h + gap + text_h

    def _progress_display_label(self, pct: int | None = None) -> str:
        if pct is None:
            pct = max(0, min(100, int(round(float(self._progress) * 100))))
        if pct >= 100:
            return "保存完成"
        if pct < 25:
            return "停止中"
        if pct < 80:
            return "收尾中"
        return f"保存中 {pct}%"

    def _progress_text_width(self, label: str) -> int:
        scale = float(self.__dict__.get("scale", 1.0))
        pad_x = max(9, int(round(9 * scale)))
        return self._measure_text("progress", label) + pad_x * 2

    def _finalizing_width(self) -> int:
        progress_w = self._progress_text_width("保存中 100%") + 4
        return max(
            int(self.__dict__.get("panel_w", 0)),
            int(self.__dict__.get("_timer_min_w", 0)),
            int(self.__dict__.get("ball", 44)) + 12,
            progress_w,
        )

    def _content_size(self) -> tuple[int, int]:
        if self._finalizing:
            return self._finalizing_width(), self.ball + self._progress_area_height()
        if self._recording:
            w = max(
                self.panel_w,
                self._timer_min_w,
                self.ball + 12,
                self.tool + 12,
                self._stop_pill_width() + 12,
            )
            extra = self._tools_height() + self._timer_h + self._stop_h
        else:
            w = max(self.ball + 6, self.tool + 6)
            extra = 0
        return w, extra + self.ball

    def _clamp_anchor(self, ax: int, ay: int) -> tuple[int, int]:
        left, top, right, bottom = get_work_area()
        half = self.ball // 2
        other = self.ball - half
        min_x = left + half
        max_x = right - other
        min_y = top + half
        max_y = bottom - other
        if max_x < min_x:
            max_x = min_x
        if max_y < min_y:
            max_y = min_y
        return int(min(max(ax, min_x), max_x)), int(min(max(ay, min_y), max_y))

    def _ball_screen_center(self) -> tuple[int, int]:
        return self._anchor_x, self._anchor_y

    def _ball_local_center(self, w: int, h: int) -> tuple[int, int]:
        local = self.__dict__.get("_ball_local")
        if (
            isinstance(local, tuple)
            and len(local) == 2
            and all(isinstance(value, int) for value in local)
        ):
            return local
        ball = int(self.__dict__.get("ball", 44))
        if self.__dict__.get("_finalizing") and not self.__dict__.get("_progress_above"):
            return w // 2, ball // 2
        return w // 2, h - ball // 2

    def _compute_layout(self) -> tuple[int, int, int, int, int, int, bool, bool]:
        w, h = self._content_size()
        left, top, right, bottom = get_work_area()
        ax, ay = self._clamp_anchor(self._anchor_x, self._anchor_y)
        half = self.ball // 2
        other = self.ball - half
        lcx = w // 2
        if w <= right - left:
            lcx = min(lcx, ax - left)
            lcx = max(lcx, ax + w - right)
            lcx = min(max(lcx, half), w - other)
        progress_above = False
        controls_below = False
        content_h = h - self.ball
        if self._finalizing:
            ph = self._progress_area_height()
            space_below = bottom - (ay + other)
            space_above = (ay - half) - top
            progress_above = space_below < ph and space_above >= ph
            lcy = h - other if progress_above else half
        elif self._recording:
            space_below = bottom - (ay + other)
            if ay - content_h < top and space_below >= content_h:
                controls_below = True
                lcy = half
            else:
                lcy = h - other
        else:
            lcy = h - other
        if h <= bottom - top:
            lcy = min(lcy, ay - top)
            lcy = max(lcy, ay + h - bottom)
            lcy = min(max(lcy, half), h - other)
        return ax - lcx, ay - lcy, w, h, lcx, lcy, progress_above, controls_below

    def _relayout(self, anchor: tuple[int, int] | None = None, force_draw: bool = False) -> None:
        if anchor is not None:
            self._anchor_x = int(round(anchor[0]))
            self._anchor_y = int(round(anchor[1]))
        ox, oy, w, h, lcx, lcy, above, below = self._compute_layout()
        self._anchor_x, self._anchor_y = ox + lcx, oy + lcy
        sig = (w, h, lcx, lcy, above, below)
        geom_changed = sig != self._layout_sig
        self._layout_sig = sig
        self._win_x, self._win_y = ox, oy
        self._ball_local = (lcx, lcy)
        self._progress_above = above
        self._controls_below = below
        hwnd = self._hwnd or get_tk_hwnd(self) or 0
        try:
            if hwnd:
                self._hwnd = hwnd
                set_window_pos(hwnd, ox, oy, w, h)
            else:
                self.geometry(f"{w}x{h}+{ox}+{oy}")
            if geom_changed:
                self.canvas.config(width=w, height=h)
        except Exception:
            try:
                self.geometry(f"{w}x{h}")
                self.canvas.config(width=w, height=h)
            except Exception:
                pass
            geom_changed = True
        if geom_changed or force_draw:
            self._draw()

    def _layout_and_draw(self, force: bool = False, anchor: tuple[int, int] | None = None):
        self._relayout(anchor=anchor, force_draw=True)

    def _current_pos(self) -> tuple[int, int]:
        hwnd = self._hwnd or get_tk_hwnd(self) or 0
        if hwnd:
            try:
                rect = wintypes.RECT()
                if ctypes.windll.user32.GetWindowRect(ctypes.c_void_p(hwnd), ctypes.byref(rect)):
                    self._hwnd = hwnd
                    return int(rect.left), int(rect.top)
            except Exception:
                pass
        try:
            return int(self.winfo_rootx()), int(self.winfo_rooty())
        except Exception:
            return self._win_x, self._win_y

    def _panel_screen_rect(self) -> tuple[int, int, int, int]:
        w, h = self._content_size()
        return self._win_x, self._win_y, self._win_x + w, self._win_y + h

    def _build_window(self):
        self.title(WIN_TITLE)
        self.overrideredirect(True)
        self.attributes("-topmost", True)
        try:
            self.wm_attributes("-transparentcolor", CHROMA)
        except Exception:
            pass
        self.configure(bg=CHROMA)
        try:
            if LOGO_ICO.exists():
                self.iconbitmap(str(LOGO_ICO))
        except Exception:
            pass
        w, h = self._content_size()
        self.geometry(f"{w}x{h}+0+0")
        self.canvas = tk.Canvas(self, width=w, height=h, bg=CHROMA, highlightthickness=0, bd=0, cursor="arrow")
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<ButtonPress-1>", self._on_press)
        self.canvas.bind("<B1-Motion>", self._on_drag)
        self.canvas.bind("<ButtonRelease-1>", self._on_release)
        self.canvas.bind("<Button-3>", self._on_right_click)
        self.canvas.bind("<Motion>", self._on_pointer_motion)
        self.canvas.bind("<Leave>", self._on_pointer_leave)

    def _place_initial(self):
        left, top, right, bottom = get_work_area()
        default_anchor = (right - self.margin - self.ball // 2, bottom - self.margin - self.ball // 2)
        anchor: tuple[int, int] | None = None
        version = self.prefs.get("prefs_version")
        if isinstance(version, int) and version >= 4 and "ball_center_x" in self.prefs and "ball_center_y" in self.prefs:
            anchor = (int(self.prefs["ball_center_x"]), int(self.prefs["ball_center_y"]))
        elif "pos_x" in self.prefs and "pos_y" in self.prefs:
            anchor = (int(self.prefs["pos_x"]) + self.ball // 2, int(self.prefs["pos_y"]) + self.ball // 2)
        if anchor is not None:
            ax, ay = anchor
            if ax < left - 60 or ay < top - 60 or ax > right + 60 or ay > bottom + 60:
                anchor = None
        if anchor is None:
            anchor = default_anchor
        self.update_idletasks()
        self._hwnd = get_tk_hwnd(self) or 0
        self._relayout(anchor=anchor, force_draw=True)

    def _build_menu(self):
        font = self._ui_font("menu", bold=False)
        self.menu = tk.Menu(self, tearoff=0, font=font)
        self.var_sys = tk.BooleanVar(value=bool(self.prefs.get("sys_audio", True)))
        self.var_mic = tk.BooleanVar(value=bool(self.prefs.get("mic_audio", True)))
        self.var_fps = tk.StringVar(value=str(self.prefs.get("fps", "30")))
        vol = str(self.prefs.get("audio_gain", "1.5"))
        if vol not in ("1.0", "1.5", "2.0", "2.5"):
            vol = "1.5"
        self.var_audio_gain = tk.StringVar(value=vol)
        self.menu.add_command(label="暂停 / 继续", command=self._toggle_pause, font=font)
        self.menu.add_command(label=STOP_LABEL, command=self._stop_record, font=font)
        self.menu.add_separator()
        self.menu.add_checkbutton(label="系统声音", variable=self.var_sys, command=self._persist, font=font)
        self.menu.add_checkbutton(label="麦克风", variable=self.var_mic, command=self._persist, font=font)
        vol_menu = tk.Menu(self.menu, tearoff=0, font=font)
        for value, label in (("1.0", "标准"), ("1.5", "增强（推荐）"), ("2.0", "很大"), ("2.5", "最大")):
            vol_menu.add_radiobutton(label=label, variable=self.var_audio_gain, value=value, command=self._persist, font=font)
        self.menu.add_cascade(label="录音音量", menu=vol_menu, font=font)
        self.menu.add_separator()
        fps_menu = tk.Menu(self.menu, tearoff=0, font=font)
        for f in ("15", "24", "30", "45", "60"):
            fps_menu.add_radiobutton(label=f"{f} FPS", variable=self.var_fps, value=f, command=self._persist, font=font)
        self.menu.add_cascade(label="帧率", menu=fps_menu, font=font)
        self.menu.add_command(label="保存位置…", command=self._choose_save_dir, font=font)
        self.menu.add_command(label="打开保存文件夹", command=self._open_save_dir, font=font)
        self.menu.add_separator()
        self.menu.add_command(label=f"关于 v{APP_VERSION}", command=self._about, font=font)
        self.menu.add_command(label="退出", command=self._quit_app, font=font)

    def _photo(self, img) -> ImageTk.PhotoImage:
        key = id(img)
        ph = self._photo_cache.get(key)
        if ph is None:
            ph = ImageTk.PhotoImage(img)
            self._photo_cache[key] = ph
            if len(self._photo_cache) > 64:
                for old_key in list(self._photo_cache)[:-48]:
                    self._photo_cache.pop(old_key, None)
        return ph

    def _set_canvas_cursor(self, cursor: str) -> None:
        if cursor == self._canvas_cursor:
            return
        try:
            self.canvas.configure(cursor=cursor)
            self._canvas_cursor = cursor
        except tk.TclError:
            pass

    def _on_pointer_motion(self, event) -> None:
        if self._closing or self._destroyed or self._dragging:
            return
        hit = self._hit_test(event.x, event.y)
        self._set_canvas_cursor("hand2" if hit is not None else "arrow")

    def _on_pointer_leave(self, _event) -> None:
        self._set_canvas_cursor("arrow")

    # ------------------------------------------------------------------ audio meter
    def _audio_meter_level(self) -> float:
        """展示用音量：未启用 / 设备不可用 / 暂停时一律归零。"""
        if not self.__dict__.get("_audio_enabled") or not self.__dict__.get("_audio_available"):
            return 0.0
        if self.__dict__.get("_paused"):
            return 0.0
        try:
            level = float(self.__dict__.get("_audio_level", 0.0) or 0.0)
            return max(0.0, min(1.0, level)) if math.isfinite(level) else 0.0
        except Exception:
            return 0.0

    def _audio_bar_heights(self, level: float, max_h: int) -> list:
        """三段竖条高度：钳制 0..1，下限 min_h、上限 max_h，绝不溢出胶囊。"""
        scale = float(self.__dict__.get("scale", 1.0))
        min_h = max(2, int(round(2 * scale)))
        try:
            max_h = max(min_h, int(max_h))
        except Exception:
            max_h = min_h
        try:
            value = float(level)
            lvl = max(0.0, min(1.0, value)) if math.isfinite(value) else 0.0
        except Exception:
            lvl = 0.0
        span = max_h - min_h
        return [min_h + int(round(span * lvl * factor)) for factor in (0.55, 0.85, 1.0)]

    def _audio_meter_layout(self, pill) -> list:
        """三段发光竖条的几何布局（不触碰 Canvas，便于无 Tk 单测）。

        返回 [(x_center, y_top, y_bottom, color, bar_width), ...]：
        - 固定在计时胶囊右侧，竖直居中；几何中心与音量无关，切换状态不跳位；
        - 启用且有真实音频：亮绿发光色；未启用 / 无设备：静止灰；
        - 音量只影响各段高度（受 _audio_bar_heights 钳制）。
        """
        px1, py1, px2, py2 = pill
        scale = float(self.__dict__.get("scale", 1.0))
        bar_w = max(2, int(round(2 * scale)))
        gap = max(2, int(round(2 * scale)))
        pad_r = max(7, int(round(7 * scale)))
        v_pad = max(6, int(round(6 * scale)))
        max_h = max(4, (py2 - py1) - v_pad)
        heights = self._audio_bar_heights(self._audio_meter_level(), max_h)
        total_w = 3 * bar_w + 2 * gap
        right = px2 - pad_r
        cy = (py1 + py2) / 2.0
        active = bool(self.__dict__.get("_audio_enabled")) and bool(self.__dict__.get("_audio_available"))
        color = "#34D399" if active else "#5F6368"
        items = []
        for i, h in enumerate(heights):
            xc = right - total_w + i * (bar_w + gap) + bar_w / 2.0
            items.append((xc, cy - h / 2.0, cy + h / 2.0, color, bar_w))
        return items

    def _draw_audio_meter(self, c: tk.Canvas, pill) -> None:
        """高 DPI 友好的矢量竖条：圆头线条，无字体字符、无位图、无黑边。"""
        try:
            for xc, y0, y1, color, bar_w in self._audio_meter_layout(pill):
                c.create_line(xc, y0, xc, y1, fill=color, width=bar_w, capstyle=tk.ROUND)
        except tk.TclError:
            pass

    def _update_audio_feedback(self, st) -> None:
        """从低频状态更新读取真实音量并做一层 UI 侧轻度平滑。"""
        self._audio_enabled = bool(getattr(st, "audio_enabled", False))
        self._audio_available = bool(getattr(st, "audio_available", False))
        try:
            raw = max(0.0, min(1.0, float(getattr(st, "audio_level", 0.0) or 0.0)))
        except Exception:
            raw = 0.0
        if not (self._audio_enabled and self._audio_available) or self._paused:
            raw = 0.0
        prev = float(self.__dict__.get("_audio_level", 0.0) or 0.0)
        self._audio_level = prev * 0.55 + raw * 0.45
        if raw <= 0.0 and self._audio_level < 0.03:
            self._audio_level = 0.0

    def _draw_timer_pill(self, c: tk.Canvas, w: int, y_top: int) -> None:
        label = format_duration(self._elapsed)
        if self._paused:
            label = f"‖ {label}"
        font = self._ui_font("timer")
        pad_x = max(8, int(8 * self.scale))
        pill_h = max(font.metrics("linespace") + 4, self._timer_h - 4)
        pill_y1 = y_top + max(1, (self._timer_h - pill_h) // 2)
        pill_y2 = pill_y1 + pill_h
        pill_x1 = pad_x // 2
        pill_x2 = w - pad_x // 2
        rad = pill_h // 2
        c.create_oval(pill_x1, pill_y1, pill_x1 + 2 * rad, pill_y2, fill="#202124", outline="")
        c.create_oval(pill_x2 - 2 * rad, pill_y1, pill_x2, pill_y2, fill="#202124", outline="")
        c.create_rectangle(pill_x1 + rad, pill_y1, pill_x2 - rad, pill_y2, fill="#202124", outline="")
        if not self._paused:
            dot_r = max(3, int(3 * self.scale))
            c.create_oval(pill_x1 + rad - dot_r, (pill_y1 + pill_y2) // 2 - dot_r, pill_x1 + rad + dot_r, (pill_y1 + pill_y2) // 2 + dot_r, fill="#EA4335", outline="")
        c.create_text((pill_x1 + pill_x2) // 2, (pill_y1 + pill_y2) // 2, text=label, fill="#FFFFFF", font=font)
        # 右侧三段真实音量竖条：固定在胶囊内缘，不遮挡居中计时文字
        self._draw_audio_meter(c, (pill_x1, pill_y1, pill_x2, pill_y2))

    def _draw_stop_pill(self, c: tk.Canvas, w: int, y_top: int) -> None:
        font = self._ui_font("stop")
        linespace = int(font.metrics("linespace"))
        vertical_pad = max(4, int(round(4 * self.scale)))
        pill_h = max(20, linespace + vertical_pad * 2)
        py1 = y_top + max(1, (self._stop_h - pill_h) // 2)
        py2 = py1 + pill_h
        pw = self._stop_pill_width()
        lcx = self._ball_local[0]
        px1 = min(max(lcx - pw // 2, 2), w - pw - 2)
        px2 = px1 + pw
        rad = pill_h // 2
        red = "#C5221F"
        c.create_oval(px1, py1, px1 + 2 * rad, py2, fill=red, outline="")
        c.create_oval(px2 - 2 * rad, py1, px2, py2, fill=red, outline="")
        c.create_rectangle(px1 + rad, py1, px2 - rad, py2, fill=red, outline="")
        pad_x = max(9, int(round(9 * self.scale)))
        gap = max(6, int(round(6 * self.scale)))
        square = max(8, int(round(linespace * 0.48)))
        if square % 2:
            square += 1
        sx1 = px1 + pad_x
        sy1 = (py1 + py2 - square) // 2
        c.create_rectangle(sx1, sy1, sx1 + square, sy1 + square, fill="#FFFFFF", outline="")
        text_x1 = sx1 + square + gap
        text_x2 = min(px2 - pad_x, text_x1 + int(font.measure(STOP_LABEL)))
        c.create_text((text_x1 + text_x2) // 2, (py1 + py2) // 2, text=STOP_LABEL, fill="#FFFFFF", font=font)
        self._hit_map.append(("stop_save", px1, py1, px2, py2))

    def _draw(self):
        c = self.canvas
        c.delete("all")
        self._ball_item_id = None
        self._hit_map = []
        w, h = self._content_size()
        lcx, lcy = self._ball_local
        half = self.ball // 2
        other = self.ball - half
        bx = lcx - half
        by = lcy - half
        if self._recording and not self._finalizing:
            kind_map = {"pen": "tool_pen", "text": "tool_text", "arrow": "tool_arrow", "rect": "tool_rect", "clear": "tool_clear"}
            if self._controls_below:
                self._draw_stop_pill(c, w, lcy + other)
                self._draw_timer_pill(c, w, lcy + other + self._stop_h)
                ty = lcy + other + self._stop_h + self._timer_h + self.tool_gap // 2
            else:
                self._draw_stop_pill(c, w, by - self._stop_h)
                self._draw_timer_pill(c, w, by - self._stop_h - self._timer_h)
                ty = self.tool_gap // 2
            x1 = min(max(lcx - self.tool // 2, 2), w - self.tool - 2)
            for tid in self._tool_ids:
                y1 = ty
                y2 = y1 + self.tool
                self._hit_map.append((tid, x1, y1, x1 + self.tool, y2))
                im = get_orb_image(self.tool, kind_map.get(tid, "tool_clear"), self._pen_color if tid == "pen" else "", self._active_tool == tid and tid != "clear")
                c.create_image(x1 + self.tool // 2, (y1 + y2) // 2, image=self._photo(im))
                ty = y2 + self.tool_gap
        if not self._finalizing:
            self._hit_map.append(("ball", bx, by, bx + self.ball, by + self.ball))
        if self._finalizing:
            kind = "finalizing"
        elif self._recording and not self._paused:
            kind = "recording"
        elif self._recording and self._paused:
            kind = "paused"
        else:
            kind = "idle"
        frame = 0 if self._finalizing else self._animation_frame
        im = get_orb_image(self.ball, kind, "", False, animation_frame=frame)
        self._ball_item_id = c.create_image(lcx, lcy, image=self._photo(im))
        if self._finalizing:
            self._draw_progress_bar(c, w)

    def _draw_progress_bar(self, c: tk.Canvas, w: int) -> None:
        pad_x = max(6, int(6 * self.scale))
        gap = max(3, int(3 * self.scale))
        bar_h = max(8, int(8 * self.scale))
        font = self._ui_font("progress")
        text_h = int(font.metrics("linespace")) + max(5, int(5 * self.scale))
        lcx, lcy = self._ball_local
        half = self.ball // 2
        other = self.ball - half
        if self._progress_above:
            area_top = lcy - half - self._progress_area_height()
            text_y = area_top
            bar_y1 = area_top + text_h + gap
        else:
            bar_y1 = lcy + other + gap
            text_y = bar_y1 + bar_h + gap
        bar_y2 = bar_y1 + bar_h
        x1 = pad_x
        x2 = w - pad_x
        if x2 <= x1 + 4:
            return
        p = max(0.0, min(1.0, float(self._progress)))
        rad = bar_h // 2
        c.create_oval(x1, bar_y1, x1 + 2 * rad, bar_y2, fill="#3C4043", outline="")
        c.create_oval(x2 - 2 * rad, bar_y1, x2, bar_y2, fill="#3C4043", outline="")
        c.create_rectangle(x1 + rad, bar_y1, x2 - rad, bar_y2, fill="#3C4043", outline="")
        fill_w = max(0, int((x2 - x1) * p))
        if fill_w > 0:
            fx2 = min(x2, x1 + max(fill_w, 2 * rad))
            c.create_oval(x1, bar_y1, x1 + 2 * rad, bar_y2, fill="#34A853", outline="")
            if fx2 > x1 + rad:
                c.create_rectangle(x1 + rad, bar_y1, max(x1 + rad, fx2 - rad), bar_y2, fill="#34A853", outline="")
            if fx2 >= x1 + 2 * rad:
                c.create_oval(fx2 - 2 * rad, bar_y1, fx2, bar_y2, fill="#34A853", outline="")
        pct = int(round(p * 100))
        label = self._progress_display_label(pct)
        max_capsule_w = w - 4
        capsule_w = self._progress_text_width(label)
        if capsule_w > max_capsule_w:
            label = f"{pct}%"
            capsule_w = self._progress_text_width(label)
        capsule_w = min(max(capsule_w, int(font.measure("0%")) + 12), max_capsule_w)
        px1 = min(max(lcx - capsule_w // 2, 2), w - capsule_w - 2)
        px2 = min(w - 2, px1 + capsule_w)
        px1 = max(2, px2 - capsule_w)
        pr = text_h // 2
        c.create_oval(px1, text_y, px1 + 2 * pr, text_y + text_h, fill="#202124", outline="")
        c.create_oval(px2 - 2 * pr, text_y, px2, text_y + text_h, fill="#202124", outline="")
        c.create_rectangle(px1 + pr, text_y, px2 - pr, text_y + text_h, fill="#202124", outline="")
        c.create_text((px1 + px2) // 2, text_y + text_h // 2, text=label, fill="#FFFFFF", font=font)

    def _hit_test(self, x: int, y: int) -> str | None:
        for tid, x1, y1, x2, y2 in self._hit_map:
            if x1 <= x <= x2 and y1 <= y <= y2:
                return tid
        return None

    def _event_screen_pos(self, event) -> tuple[int, int]:
        try:
            return int(event.x_root), int(event.y_root)
        except Exception:
            return get_cursor_pos()

    def _on_press(self, event):
        if self._closing:
            return
        self._dragging = False
        self._click_armed = True
        self._press_tool = self._hit_test(event.x, event.y)
        if not self._hwnd:
            self._hwnd = get_tk_hwnd(self) or 0
        cx, cy = self._event_screen_pos(event)
        self._drag_off_x = cx - self._anchor_x
        self._drag_off_y = cy - self._anchor_y
        self._press_cx, self._press_cy = cx, cy

    def _on_drag(self, event):
        if not self._click_armed and not self._dragging:
            return
        cx, cy = self._event_screen_pos(event)
        if abs(cx - self._press_cx) > self.drag_threshold or abs(cy - self._press_cy) > self.drag_threshold:
            self._dragging = True
            self._click_armed = False
            self._press_tool = None
        if self._dragging:
            self._relayout(anchor=(cx - self._drag_off_x, cy - self._drag_off_y))

    def _on_release(self, event):
        was_drag = self._dragging
        armed = self._click_armed
        tool = self._press_tool
        self._dragging = False
        self._click_armed = False
        self._press_tool = None
        if was_drag:
            cx, cy = self._event_screen_pos(event)
            self._relayout(anchor=(cx - self._drag_off_x, cy - self._drag_off_y))
            self._persist()
            return
        if not armed:
            return
        hit = self._hit_test(event.x, event.y) or tool
        if hit is None:
            return
        if hit == "ball":
            self._close_palette()
            self._toggle_record()
        elif hit == "stop_save" and self._recording and not self._finalizing and not self._busy:
            self._close_palette()
            self._stop_record()
        elif hit == "pen" and self._recording:
            self._on_pen_tool()
        elif hit == "text" and self._recording:
            self._toggle_simple_tool("text")
        elif hit == "arrow" and self._recording:
            self._toggle_simple_tool("arrow")
        elif hit == "rect" and self._recording:
            self._toggle_simple_tool("rect")
        elif hit == "clear" and self._recording:
            self._tool_clear()

    def _on_right_click(self, event):
        if self._closing:
            return
        self._click_armed = False
        self._dragging = False
        hit = self._hit_test(event.x, event.y)
        if self._recording and not self._finalizing and hit == "pen":
            self._show_color_palette()
            return
        try:
            can_ctrl = self._recording and not self._finalizing and not self._busy
            st = "normal" if can_ctrl else "disabled"
            self.menu.entryconfig(0, state=st)
            self.menu.entryconfig(1, state=st)
            cx, cy = self._event_screen_pos(event)
            self.menu.tk_popup(cx, cy)
        finally:
            try:
                self.menu.grab_release()
            except Exception:
                pass

    def _ensure_annotator(self) -> AnnotatorOverlay:
        if self._annotator is None or not self._annotator.is_alive():
            self._annotator = AnnotatorOverlay(self, scale=self.scale, avoid_rects_provider=self._avoid_rects)
            self.lift()
            self.attributes("-topmost", True)
            self._apply_exclude()
        return self._annotator

    def _avoid_rects(self) -> list[tuple[int, int, int, int]]:
        rects = [self._panel_screen_rect()]
        if self._palette is not None:
            try:
                if self._palette.winfo_exists():
                    px = int(self._palette.winfo_rootx())
                    py = int(self._palette.winfo_rooty())
                    pw = int(self._palette.winfo_width())
                    ph = int(self._palette.winfo_height())
                    rects.append((px, py, px + pw, py + ph))
            except Exception:
                pass
        return rects

    def _set_tool_mode(self, mode: str | None):
        self._active_tool = mode
        if mode is None:
            if self._annotator and self._annotator.is_alive():
                self._annotator.set_mode(None)
        else:
            ann = self._ensure_annotator()
            ann.set_color(self._pen_color)
            ann.set_mode(mode)
        self._draw()
        self.lift()
        self.attributes("-topmost", True)

    def _on_pen_tool(self):
        if not self._recording:
            return
        if self._active_tool != "pen":
            self._close_palette()
            self._set_tool_mode("pen")
            return
        if self._palette is not None:
            try:
                if self._palette.winfo_exists():
                    self._close_palette()
                    self._set_tool_mode(None)
                    return
            except Exception:
                pass
        self._show_color_palette()

    def _toggle_simple_tool(self, name: str):
        if not self._recording:
            return
        self._close_palette()
        if self._active_tool == name:
            self._set_tool_mode(None)
        else:
            self._set_tool_mode(name)

    def _show_color_palette(self):
        self._close_palette()
        if not self._recording:
            return
        dark = False
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as key:
                val, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
                dark = int(val) == 0
        except Exception:
            dark = False
        bg = "#0F172A" if dark else "#F8FAFC"
        fg = "#94A3B8" if dark else "#64748B"
        btn_bg = "#334155" if dark else "#E2E8F0"
        btn_fg = "#F8FAFC" if dark else "#0F172A"
        outline_idle = "#475569" if dark else "#94A3B8"
        pal = tk.Toplevel(self)
        self._palette = pal
        pal.overrideredirect(True)
        pal.attributes("-topmost", True)
        pal.configure(bg=bg)
        pad = max(4, int(4 * self.scale))
        cell = max(24, int(22 * self.scale))
        frm = tk.Frame(pal, bg=bg, padx=pad, pady=pad)
        frm.pack()
        tk.Label(frm, text="颜色", bg=bg, fg=fg, font=self._ui_font("small", bold=False)).pack(anchor="w", pady=(0, 4))
        row = tk.Frame(frm, bg=bg)
        row.pack()
        def pick(col: str):
            self._pen_color = col
            ann = self._ensure_annotator()
            ann.set_color(col)
            self._active_tool = "pen"
            ann.set_mode("pen")
            self._close_palette()
            self._draw()
            self.lift()
            self.attributes("-topmost", True)
        for col in PEN_COLORS:
            b = tk.Canvas(row, width=cell, height=cell, bg=bg, highlightthickness=0, cursor="hand2")
            b.pack(side="left", padx=2)
            outline = "#38BDF8" if col == self._pen_color else outline_idle
            b.create_oval(3, 3, cell - 3, cell - 3, fill=col, outline=outline, width=2)
            b.bind("<Button-1>", lambda e, c=col: pick(c))
        tk.Button(frm, text="关闭画笔", font=self._ui_font("small", bold=False), bg=btn_bg, fg=btn_fg, relief="flat", command=lambda: (self._close_palette(), self._set_tool_mode(None))).pack(fill="x", pady=(6, 0))
        pal.update_idletasks()
        px, py = self._win_x, self._win_y
        pw, _ = self._content_size()
        ww, hh = pal.winfo_reqwidth(), pal.winfo_reqheight()
        x = px - ww - 8
        if x < 0:
            x = px + pw + 8
        pal.geometry(f"{ww}x{hh}+{x}+{py}")

    def _close_palette(self):
        p = self._palette
        self._palette = None
        if p is not None:
            try:
                p.destroy()
            except Exception:
                pass

    def _tool_clear(self):
        self._close_palette()
        if self._annotator and self._annotator.is_alive():
            self._annotator.clear()
        self.lift()

    def _close_annotator(self):
        self._active_tool = None
        self._close_palette()
        ann = self._annotator
        self._annotator = None
        if ann is not None:
            try:
                ann.close()
            except Exception:
                pass

    def _toggle_record(self):
        if self._closing or self._busy or self._finalizing:
            return
        now = time.perf_counter()
        if now - self._last_toggle_ms < 0.45:
            return
        self._last_toggle_ms = now
        if self._recording:
            self._toggle_pause()
        else:
            self._start_record()

    def _start_record(self):
        save_dir = self.prefs.get("save_dir", DEFAULT_SAVE)
        try:
            Path(save_dir).mkdir(parents=True, exist_ok=True)
        except Exception as e:
            messagebox.showerror(APP_NAME, f"无法创建保存目录：\n{e}", parent=self)
            return
        try:
            fps = int(self.var_fps.get())
        except ValueError:
            fps = 30
        try:
            audio_gain = float(self.var_audio_gain.get())
        except ValueError:
            audio_gain = 1.5
        audio_gain = max(0.5, min(5.0, audio_gain))
        cfg = RecorderConfig(
            mode=CaptureMode.FULLSCREEN,
            monitor_index=1,
            fps=fps,
            include_mic=bool(self.var_mic.get()),
            include_system=bool(self.var_sys.get()),
            audio_gain=audio_gain,
            save_dir=save_dir,
        )
        self._busy = True
        try:
            self._apply_exclude()
            self.recorder.start(cfg)
        except Exception as e:
            self._busy = False
            messagebox.showerror(APP_NAME, f"无法开始录制：\n{e}", parent=self)
            return
        self._busy = False
        anchor = self._ball_screen_center()
        self._recording = True
        self._paused = False
        self._elapsed = 0.0
        self._active_tool = None
        self._audio_enabled = False
        self._audio_available = False
        self._audio_level = 0.0
        self._layout_and_draw(anchor=anchor)
        self._apply_exclude()

    def _stop_record(self):
        if self._closing or not self._recording or self._busy:
            return
        self._begin_stop(exit_after=False)

    def _begin_stop(self, *, exit_after: bool) -> None:
        self._exit_after_stop = self._exit_after_stop or bool(exit_after)
        if self._stop_thread is not None and self._stop_thread.is_alive():
            return
        anchor = self._ball_screen_center()
        self._busy = True
        self._finalizing = True
        self._progress = 0.02
        self._progress_msg = "正在生成并安全退出…" if self._exit_after_stop else "正在停止采集…"
        self._close_annotator()
        self._layout_and_draw(force=True, anchor=anchor)
        def worker():
            path, err = "", ""
            try:
                path = self.recorder.stop()
            except Exception as e:
                err = str(e)
                path = self.recorder.status.output_path
            self._mailbox.post("stop_done", path, err)
        self._stop_thread = threading.Thread(target=worker, daemon=False, name="screen-recorder-finalizer")
        self._stop_thread.start()

    def _after_stop(self, path: str, err: str):
        self._stop_completion_job = None
        if self._destroyed:
            return
        anchor = self._ball_screen_center()
        self._busy = False
        self._recording = False
        self._paused = False
        self._finalizing = False
        self._progress = 0.0
        self._progress_msg = ""
        self._elapsed = 0.0
        self._active_tool = None
        self._audio_enabled = False
        self._audio_available = False
        self._audio_level = 0.0
        self._close_annotator()
        self._layout_and_draw(force=True, anchor=anchor)
        self._apply_exclude()
        self.lift()
        if err and path and Path(path).is_file():
            messagebox.showwarning(APP_NAME, f"已保存，但有问题：\n{err}\n\n{path}", parent=self)
        elif err:
            messagebox.showerror(APP_NAME, f"保存失败：\n{err}", parent=self)

    def _toggle_pause(self):
        if not self._recording or self._finalizing:
            return
        if self._paused:
            self.recorder.resume()
            self._paused = False
        else:
            self.recorder.pause()
            self._paused = True
            # 暂停：音量竖条立即归零
            self._audio_level = 0.0
        self._layout_and_draw()

    def _on_status(self, st):
        self._mailbox.post("status", st)

    def _pump_ui_events(self) -> None:
        self._ui_pump_job = None
        if self._destroyed:
            return
        for event in self._mailbox.drain():
            try:
                kind, *payload = event
                if kind == "status":
                    self._apply_status(payload[0])
                elif kind == "stop_done":
                    self._handle_stop_done(str(payload[0]), str(payload[1]))
            except tk.TclError:
                self._destroyed = True
                return
        if not self._destroyed:
            self._ui_pump_job = self.after(25, self._pump_ui_events)

    def _apply_status(self, st) -> None:
        if not st.recording and not self._recording and not st.finalizing and not self._finalizing:
            return
        anchor = self._ball_screen_center()
        need_layout = self._recording != st.recording or (bool(st.finalizing) and not self._finalizing)
        if st.recording or st.finalizing:
            self._recording = st.recording or self._recording
        if not st.finalizing and not st.recording and not self._busy:
            self._recording = False
        self._paused = st.paused
        self._elapsed = st.elapsed
        # 真实音量反馈：随低频状态定时器（5Hz）进入，不做高频整窗重绘
        self._update_audio_feedback(st)
        self._blink = not self._blink
        if st.finalizing or self._finalizing:
            self._finalizing = bool(st.finalizing) or self._busy
            self._progress = float(getattr(st, "progress", 0.0) or 0.0)
            self._progress_msg = st.message or self._progress_msg
        if need_layout:
            self._layout_and_draw(anchor=anchor)
            return
        if self._finalizing:
            now = time.perf_counter()
            if now - self._last_progress_draw < 0.08 and self._progress < 0.999:
                return
            self._last_progress_draw = now
        self._draw()

    def _handle_stop_done(self, path: str, err: str) -> None:
        self._stop_thread = None
        if self._closing or self._exit_after_stop:
            self._finish_quit()
            return
        self._progress = 1.0 if not err else max(self._progress, 0.98)
        self._progress_msg = "保存完成" if not err else "保存完成但有问题"
        self._draw()
        self._stop_completion_job = self.after(320, lambda: self._after_stop(path, err))

    def _animate_ball_frame(self) -> None:
        if self._destroyed or self._closing:
            return
        item_id = self._ball_item_id
        if item_id is None:
            return
        if self._finalizing:
            kind = "finalizing"
            frame = 0
        elif self._recording and not self._paused:
            kind = "recording"
            frame = self._animation_frame
        elif self._recording and self._paused:
            kind = "paused"
            frame = self._animation_frame
        else:
            kind = "idle"
            frame = self._animation_frame
        try:
            im = get_orb_image(self.ball, kind, "", False, animation_frame=frame)
            self.canvas.itemconfigure(item_id, image=self._photo(im))
        except (tk.TclError, RuntimeError):
            self._ball_item_id = None

    def _animate_main_control(self) -> None:
        self._animation_job = None
        if self._destroyed:
            return
        self._animation_frame = (self._animation_frame + 1) % 12
        if not self._finalizing and not self._busy:
            self._animate_ball_frame()
        self._animation_job = self.after(90, self._animate_main_control)

    def _choose_save_dir(self):
        d = filedialog.askdirectory(parent=self, initialdir=self.prefs.get("save_dir", DEFAULT_SAVE), title="选择录屏保存位置")
        if d:
            self.prefs["save_dir"] = d
            self._persist()

    def _open_save_dir(self):
        d = self.prefs.get("save_dir", DEFAULT_SAVE)
        Path(d).mkdir(parents=True, exist_ok=True)
        try:
            os.startfile(d)
        except Exception as e:
            messagebox.showerror(APP_NAME, str(e), parent=self)

    def _about(self):
        messagebox.showinfo(APP_NAME, f"{APP_NAME} v{APP_VERSION}\nDPI {self.dpi}\n\n单击主球：开始 / 暂停 / 继续（暂停不会生成视频）\n红色「停止并保存」控件或右键 → 停止并保存（显示生成进度）\n录制中：画笔 · 文字 · 箭头 · 方框 · 清\n文字：点击输入，回车结束，可拖动/右下角缩放\n计时胶囊右侧竖条显示真实录音音量\n右键：系统声/麦克风、录音音量、帧率\n控件不入镜", parent=self)

    def _persist(self):
        self.prefs.update({"prefs_version": PREFS_VERSION, "save_dir": self.prefs.get("save_dir", DEFAULT_SAVE), "sys_audio": bool(self.var_sys.get()), "mic_audio": bool(self.var_mic.get()), "audio_gain": self.var_audio_gain.get(), "fps": self.var_fps.get(), "ball_center_x": self._anchor_x, "ball_center_y": self._anchor_y, "pos_x": self._win_x, "pos_y": self._win_y, "dpi": self.dpi})
        save_prefs(self.prefs)

    def _cache_hwnd_and_exclude(self):
        self.update_idletasks()
        hwnd = get_tk_hwnd(self)
        if hwnd:
            self._hwnd = hwnd
        try:
            h = ctypes.windll.user32.FindWindowW(None, WIN_TITLE)
            if h:
                self._hwnd = int(h)
        except Exception:
            pass
        self._apply_exclude()

    def _apply_exclude(self):
        exclude_tk_window(self, True)
        if self._hwnd:
            set_exclude_from_capture(self._hwnd, True)
        try:
            h = ctypes.windll.user32.FindWindowW(None, WIN_TITLE)
            if h:
                set_exclude_from_capture(int(h), True)
        except Exception:
            pass

    def _quit_app(self):
        if self._closing or self._destroyed:
            return
        stop_active = self._stop_thread is not None and self._stop_thread.is_alive()
        recorder_active = self.recorder.status.recording
        active = self._recording or self._finalizing or self._busy or stop_active or recorder_active
        if active:
            prompt = "视频正在生成，生成完成后安全退出？" if self._finalizing or stop_active else "正在录制，停止、生成视频后安全退出？"
            if not messagebox.askyesno(APP_NAME, prompt, parent=self):
                return
        self._closing = True
        self._exit_after_stop = active
        self._close_annotator()
        if active:
            self._begin_stop(exit_after=True)
            return
        self._finish_quit()

    def _finish_quit(self) -> None:
        if self._destroyed:
            return
        self.recorder.on_status = None
        self._mailbox.close()
        for attr in ("_ui_pump_job", "_animation_job", "_stop_completion_job"):
            job = getattr(self, attr, None)
            if job:
                try:
                    self.after_cancel(job)
                except tk.TclError:
                    pass
                setattr(self, attr, None)
        for job in self._startup_jobs:
            try:
                self.after_cancel(job)
            except tk.TclError:
                pass
        self._startup_jobs = []
        try:
            self._persist()
        except Exception:
            pass
        self._destroyed = True
        try:
            self.destroy()
        except tk.TclError:
            pass


def main():
    enable_dpi_awareness()
    FloatingRecorder(dpi=get_dpi()).mainloop()


if __name__ == "__main__":
    main()
