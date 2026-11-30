# -*- coding: utf-8 -*-
"""
屏幕录制核心引擎
- 全屏 / 区域 / 应用窗口
- 可选麦克风 + 系统声音（WASAPI loopback）
- 不限时长，边录边写盘
- 结束后 ffmpeg 校正时间轴 + 混流封装 MP4

时间轴完整性约定：
- 录制时长的唯一真值是「活动录制墙钟时长」：开始到停止，减去全部暂停时长。
  stop() 入口立即冻结该值，之后的编码/封装耗时绝不再计入。
- 采集端 ffmpeg 以声明 fps 解释 rawvideo 帧，实际抓帧不足时临时视频会偏短；
  最终保存阶段必须用 setpts 时间轴校正 + CFR 重采样/重新编码把输出时长
  对齐到冻结的活动时长，禁止以 frames/configured_fps 作为最终时长，禁止丢帧凑时长。
- 音频经异步重采样 + 尾部静音填充 + 精确裁切对齐到同一目标时长；不使用 -shortest。
- 输出后再次探测媒体时长，偏差超过 max(0.25s, 2/FPS) 即判定保存失败。

真实音量反馈：
- RecorderStatus.audio_enabled / audio_available / audio_level（0..1）线程安全、
  向后兼容；音量来自实际写入的 PCM（RMS/峰值混合 + 快攻慢释平滑），
  暂停 / 无设备 / 静音时归零。音频线程不直接高频通知 UI，由低频定时器携带。
"""

from __future__ import annotations

import os
import queue
import re
import subprocess
import tempfile
import threading
import time
import wave
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Callable, List, Optional, Tuple

import numpy as np

try:
    import mss
    import mss.tools
except ImportError:
    mss = None  # type: ignore

try:
    import sounddevice as sd
except ImportError:
    sd = None  # type: ignore

try:
    import soundcard as sc
except ImportError:
    sc = None  # type: ignore

try:
    import imageio_ffmpeg
except ImportError:
    imageio_ffmpeg = None  # type: ignore

from window_picker import get_window_rect, is_window_alive


APP_NAME = "屏幕录制工具"
APP_VERSION = "1.6.6"

# 默认增益：麦克风/系统 loopback 电平通常偏低，适当放大后再软限幅
DEFAULT_MIC_GAIN = 2.8
DEFAULT_SYS_GAIN = 2.2
DEFAULT_AUDIO_GAIN = 1.0  # 总音量倍率（UI 可调，叠乘到各路）


class CaptureMode(str, Enum):
    FULLSCREEN = "fullscreen"
    REGION = "region"
    WINDOW = "window"


@dataclass
class RecorderConfig:
    mode: CaptureMode = CaptureMode.FULLSCREEN
    monitor_index: int = 1  # mss: 1=主屏, 0=全部
    region: Optional[Tuple[int, int, int, int]] = None  # left, top, width, height
    window_hwnd: Optional[int] = None
    fps: int = 30
    include_mic: bool = True
    include_system: bool = True
    sample_rate: int = 48000  # 高保真默认 48kHz
    # 音频增益（线性倍率，1.0=原样；>1 放大）
    mic_gain: float = DEFAULT_MIC_GAIN
    sys_gain: float = DEFAULT_SYS_GAIN
    audio_gain: float = DEFAULT_AUDIO_GAIN  # 总倍率，叠乘到 mic/sys
    save_dir: str = field(default_factory=lambda: str(Path.home() / "Videos" / "ScreenRecords"))
    filename: Optional[str] = None  # 不含路径；None 则自动生成


@dataclass
class RecorderStatus:
    recording: bool = False
    paused: bool = False
    elapsed: float = 0.0
    frames: int = 0
    output_path: str = ""
    error: str = ""
    message: str = ""
    # 停止后生成/封装阶段（暂停不会进入此状态）
    finalizing: bool = False
    progress: float = 0.0  # 0.0 ~ 1.0
    # ---- 真实音频反馈（向后兼容的新增字段，均有默认值）----
    audio_enabled: bool = False  # 配置启用了麦克风或系统声音
    audio_available: bool = False  # 至少一路音频设备真实打开并有 PCM 流动
    audio_level: float = 0.0  # 标准化音量 0..1（实际录入 PCM 的 RMS/峰值混合 + 平滑）


class ScreenRecorder:
    def __init__(
        self,
        on_status: Optional[Callable[[RecorderStatus], None]] = None,
    ):
        self.on_status = on_status
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._pause_event = threading.Event()
        self._pause_event.set()  # set = not paused
        self._threads: List[threading.Thread] = []
        self._status = RecorderStatus()
        self._config: Optional[RecorderConfig] = None
        self._start_time = 0.0
        self._pause_accum = 0.0
        self._pause_started = 0.0
        self._frozen_duration = 0.0  # stop() 入口冻结的活动墙钟时长
        self._level_smooth = 0.0  # 音量平滑内部状态（仅音频线程写）
        self._temp_dir: Optional[str] = None
        self._video_path: Optional[str] = None
        self._audio_path: Optional[str] = None
        self._ffmpeg_proc: Optional[subprocess.Popen] = None
        self._frame_size: Tuple[int, int] = (0, 0)
        self._audio_queue: queue.Queue = queue.Queue()

    # ------------------------------------------------------------------ public
    @property
    def status(self) -> RecorderStatus:
        with self._lock:
            return RecorderStatus(**self._status.__dict__)

    def is_recording(self) -> bool:
        return self._status.recording

    def start(self, config: RecorderConfig) -> None:
        if self._status.recording:
            raise RuntimeError("已在录制中")
        if mss is None:
            raise RuntimeError("缺少 mss 库")
        if imageio_ffmpeg is None:
            raise RuntimeError("缺少 imageio-ffmpeg")

        self._config = config
        self._stop_event.clear()
        self._pause_event.set()
        self._pause_accum = 0.0
        self._pause_started = 0.0
        self._frozen_duration = 0.0
        self._level_smooth = 0.0

        save_dir = Path(config.save_dir)
        save_dir.mkdir(parents=True, exist_ok=True)

        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        name = config.filename or f"录屏_{stamp}.mp4"
        if not name.lower().endswith(".mp4"):
            name += ".mp4"
        output = save_dir / name

        self._temp_dir = tempfile.mkdtemp(prefix="screenrec_")
        self._video_path = os.path.join(self._temp_dir, "video.mp4")
        self._audio_path = os.path.join(self._temp_dir, "audio.wav")

        # 探测尺寸
        left, top, width, height = self._resolve_geometry(config)
        # H.264 要求偶数尺寸
        width -= width % 2
        height -= height % 2
        if width < 16 or height < 16:
            raise RuntimeError("录制区域过小或无效")
        self._frame_size = (width, height)

        ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
        fps = max(5, min(60, int(config.fps)))
        cmd = [
            ffmpeg,
            "-y",
            "-f",
            "rawvideo",
            "-vcodec",
            "rawvideo",
            "-pix_fmt",
            "bgr24",
            "-s",
            f"{width}x{height}",
            "-r",
            str(fps),
            "-i",
            "-",
            "-an",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-crf",
            "23",
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
            self._video_path,
        ]
        startupinfo = None
        creationflags = 0
        if os.name == "nt":
            startupinfo = subprocess.STARTUPINFO()
            startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            creationflags = subprocess.CREATE_NO_WINDOW

        self._ffmpeg_proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            startupinfo=startupinfo,
            creationflags=creationflags,
        )

        need_audio = bool(config.include_mic or config.include_system)
        with self._lock:
            self._status = RecorderStatus(
                recording=True,
                paused=False,
                elapsed=0.0,
                frames=0,
                output_path=str(output),
                error="",
                message="录制中…",
                finalizing=False,
                progress=0.0,
                audio_enabled=need_audio,
                audio_available=False,
                audio_level=0.0,
            )
        self._start_time = time.perf_counter()
        self._notify()

        vt = threading.Thread(target=self._video_loop, args=(config, fps), daemon=True, name="video")
        self._threads = [vt]
        vt.start()

        if need_audio:
            at = threading.Thread(
                target=self._audio_loop,
                args=(config,),
                daemon=True,
                name="audio",
            )
            self._threads.append(at)
            at.start()

        tt = threading.Thread(target=self._timer_loop, daemon=True, name="timer")
        self._threads.append(tt)
        tt.start()

    def pause(self) -> None:
        if not self._status.recording or self._status.paused:
            return
        self._pause_event.clear()
        self._pause_started = time.perf_counter()
        with self._lock:
            self._status.paused = True
            self._status.message = "已暂停"
            self._status.audio_level = 0.0
        self._level_smooth = 0.0
        self._notify()

    def resume(self) -> None:
        if not self._status.recording or not self._status.paused:
            return
        if self._pause_started:
            self._pause_accum += time.perf_counter() - self._pause_started
            self._pause_started = 0.0
        self._pause_event.set()
        with self._lock:
            self._status.paused = False
            self._status.message = "录制中…"
        self._notify()

    def stop(self) -> str:
        """停止录制并返回最终输出路径。失败抛异常。

        注意：仅「停止」会收尾并生成最终 MP4；暂停只是停采，不会封装视频。
        进入 stop() 立即冻结活动墙钟时长（开始→现在减去全部暂停），之后的
        编码 / 时间轴校正 / 混流耗时绝不再计入。最终输出时长必须与冻结值一致，
        偏差超过 max(0.25s, 2/FPS) 视为保存失败并抛出异常。
        """
        if not self._status.recording:
            return self._status.output_path

        # 冻结活动录制时长：这是输出视频时长的唯一目标真值
        self._freeze_active_duration()
        self._set_progress(0.02, "正在停止采集…", finalizing=True)

        self._stop_event.set()
        self._pause_event.set()

        for t in self._threads:
            t.join(timeout=8)
        self._threads.clear()
        self._set_progress(0.12, "正在收尾视频编码…", finalizing=True)

        # 关闭 ffmpeg 输入；长录像 +faststart 收尾可能较慢
        if self._ffmpeg_proc is not None:
            try:
                if self._ffmpeg_proc.stdin:
                    self._ffmpeg_proc.stdin.close()
            except Exception:
                pass
            self._wait_encoder_process(self._ffmpeg_proc, p0=0.12, p1=0.38, label="正在收尾视频编码…")
            self._ffmpeg_proc = None

        output = self._status.output_path
        err = ""
        try:
            self._set_progress(0.40, "正在校正视频时间轴…", finalizing=True)
            self._finalize(output)
            self._set_progress(1.0, "生成完成", finalizing=True)
        except Exception as e:
            err = str(e)

        with self._lock:
            self._status.recording = False
            self._status.paused = False
            self._status.finalizing = False
            self._status.progress = 1.0 if not err else self._status.progress
            self._status.audio_level = 0.0
            if self._frozen_duration > 0:
                self._status.elapsed = float(self._frozen_duration)
            if err:
                self._status.error = err
                self._status.message = f"完成但有错误: {err}"
            else:
                self._status.message = "录制完成"
                self._status.error = ""
        self._notify()
        self._cleanup_temp(keep_output=True)

        if err:
            raise RuntimeError(err)
        return output

    def _set_progress(self, progress: float, message: str, *, finalizing: bool = True) -> None:
        with self._lock:
            self._status.finalizing = finalizing
            self._status.progress = max(0.0, min(1.0, float(progress)))
            self._status.message = message
        self._notify()

    def _wait_encoder_process(
        self,
        proc: subprocess.Popen,
        *,
        p0: float,
        p1: float,
        label: str,
        timeout: float = 600.0,
    ) -> None:
        """等待采集端 ffmpeg 退出；无细粒度进度时在区间内缓动，避免界面像卡住。"""
        t0 = time.perf_counter()
        while True:
            rc = proc.poll()
            if rc is not None:
                break
            elapsed = time.perf_counter() - t0
            if elapsed > timeout:
                try:
                    proc.kill()
                except Exception:
                    pass
                try:
                    proc.wait(timeout=5)
                except Exception:
                    pass
                break
            # 对数缓动：前期走得快，接近 p1 变慢，始终不到终点
            ratio = min(0.95, 1.0 - (1.0 / (1.0 + elapsed / 8.0)))
            self._set_progress(p0 + (p1 - p0) * ratio, label, finalizing=True)
            time.sleep(0.25)
        self._set_progress(p1, label, finalizing=True)

    # ------------------------------------------------------------------ active wall-clock duration
    def _current_active_elapsed(self) -> float:
        """当前活动录制墙钟时长：开始到现在，减去全部暂停（含进行中的暂停）。"""
        if not self._start_time:
            return 0.0
        accum = float(self._pause_accum)
        if self._status.paused and self._pause_started:
            accum += max(0.0, time.perf_counter() - self._pause_started)
        return max(0.0, time.perf_counter() - self._start_time - accum)

    def _freeze_active_duration(self) -> float:
        """stop() 入口调用：冻结活动时长，之后的编码/保存耗时不再计入。"""
        self._frozen_duration = self._current_active_elapsed()
        return self._frozen_duration

    def _target_duration(self) -> float:
        """最终输出视频必须对齐的目标时长（秒）。绝不再使用 frames/fps。"""
        if self._frozen_duration and self._frozen_duration > 0:
            return float(self._frozen_duration)
        return max(0.05, self._current_active_elapsed())

    @staticmethod
    def _compute_timeline_scale(src_duration: float, target_duration: float) -> float:
        """setpts 缩放系数：target / src。源时长无效时退化为 1.0，并钳制到安全区间。"""
        src = float(src_duration or 0.0)
        target = float(target_duration or 0.0)
        if src <= 0.01 or target <= 0.0:
            return 1.0
        scale = target / src
        return max(0.05, min(20.0, scale))

    @staticmethod
    def _duration_tolerance(fps: float) -> float:
        """最终时长校验容差：max(0.25 秒, 2 / FPS)。"""
        try:
            fps = float(fps)
        except Exception:
            fps = 30.0
        if fps <= 0:
            fps = 30.0
        return max(0.25, 2.0 / fps)

    @staticmethod
    def _video_sync_args(scale: float, fps: int) -> List[str]:
        """时间轴校正的重采样策略。

        scale >= 1（实际抓帧偏慢，需拉伸）：CFR 重采样到声明 fps，只复制不丢帧；
        scale < 1（实际抓帧偏多）：直通时间戳，保留全部已抓帧。
        """
        if float(scale) >= 1.0:
            return ["-r", str(int(fps)), "-vsync", "cfr"]
        return ["-vsync", "passthrough"]

    # ------------------------------------------------------------------ media probing
    @staticmethod
    def _parse_ffmpeg_duration(text: str) -> float:
        """从 `ffmpeg -i` 的输出里解析 `Duration: HH:MM:SS.xx`。失败返回 0.0。"""
        if not text:
            return 0.0
        m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", text)
        if not m:
            return 0.0
        try:
            return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
        except Exception:
            return 0.0

    @staticmethod
    def _probe_media_duration(path: str) -> float:
        """用打包内置的 ffmpeg 探测容器时长（秒）。带超时与容错，失败返回 0.0。"""
        if not path or not os.path.isfile(path) or imageio_ffmpeg is None:
            return 0.0
        try:
            ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
        except Exception:
            return 0.0
        startupinfo = None
        creationflags = 0
        if os.name == "nt":
            startupinfo = subprocess.STARTUPINFO()
            startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            creationflags = subprocess.CREATE_NO_WINDOW
        try:
            proc = subprocess.run(
                [ffmpeg, "-hide_banner", "-i", path],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                timeout=20,
                startupinfo=startupinfo,
                creationflags=creationflags,
            )
        except Exception:
            return 0.0
        try:
            text = (proc.stderr or b"").decode("utf-8", errors="ignore")
        except Exception:
            return 0.0
        return ScreenRecorder._parse_ffmpeg_duration(text)

    # ------------------------------------------------------------------ geometry
    def _resolve_geometry(self, config: RecorderConfig) -> Tuple[int, int, int, int]:
        if config.mode == CaptureMode.REGION and config.region:
            return config.region
        if config.mode == CaptureMode.WINDOW and config.window_hwnd:
            r = get_window_rect(config.window_hwnd)
            if r:
                return r
            raise RuntimeError("目标窗口无效或已关闭")
        # fullscreen
        with mss.mss() as sct:
            mon = sct.monitors[config.monitor_index if config.monitor_index < len(sct.monitors) else 1]
            return mon["left"], mon["top"], mon["width"], mon["height"]

    def _current_bbox(self, config: RecorderConfig) -> Optional[dict]:
        w_target, h_target = self._frame_size
        if config.mode == CaptureMode.WINDOW and config.window_hwnd:
            if not is_window_alive(config.window_hwnd):
                return None
            r = get_window_rect(config.window_hwnd)
            if not r:
                return None
            left, top, width, height = r
            # 裁剪到目标偶数尺寸（窗口变化时居中裁切/填充在循环里处理）
            return {"left": left, "top": top, "width": width, "height": height}

        if config.mode == CaptureMode.REGION and config.region:
            left, top, width, height = config.region
            return {"left": left, "top": top, "width": width, "height": height}

        with mss.mss() as sct:
            mon = sct.monitors[config.monitor_index if config.monitor_index < len(sct.monitors) else 1]
            return {
                "left": mon["left"],
                "top": mon["top"],
                "width": mon["width"],
                "height": mon["height"],
            }

    # ------------------------------------------------------------------ video
    def _video_loop(self, config: RecorderConfig, fps: int):
        assert self._ffmpeg_proc and self._ffmpeg_proc.stdin
        frame_interval = 1.0 / fps
        tw, th = self._frame_size
        stdin = self._ffmpeg_proc.stdin

        try:
            with mss.mss() as sct:
                next_t = time.perf_counter()
                while not self._stop_event.is_set():
                    self._pause_event.wait()
                    if self._stop_event.is_set():
                        break

                    bbox = self._current_bbox(config)
                    if bbox is None:
                        # 窗口丢失：写黑帧保持时长
                        frame = np.zeros((th, tw, 3), dtype=np.uint8)
                    else:
                        # 抓取区域可能比目标大/小，统一 resize
                        grab = {
                            "left": int(bbox["left"]),
                            "top": int(bbox["top"]),
                            "width": max(2, int(bbox["width"])),
                            "height": max(2, int(bbox["height"])),
                        }
                        # 偶数
                        grab["width"] -= grab["width"] % 2
                        grab["height"] -= grab["height"] % 2
                        if grab["width"] < 2 or grab["height"] < 2:
                            frame = np.zeros((th, tw, 3), dtype=np.uint8)
                        else:
                            shot = sct.grab(grab)
                            # BGRA -> BGR
                            arr = np.frombuffer(shot.raw, dtype=np.uint8).reshape(
                                shot.height, shot.width, 4
                            )
                            frame = arr[:, :, :3].copy()
                            if frame.shape[0] != th or frame.shape[1] != tw:
                                frame = self._resize_bgr(frame, tw, th)

                    try:
                        stdin.write(frame.tobytes())
                    except (BrokenPipeError, OSError):
                        break

                    with self._lock:
                        self._status.frames += 1

                    next_t += frame_interval
                    sleep = next_t - time.perf_counter()
                    if sleep > 0:
                        time.sleep(sleep)
                    else:
                        # 掉帧：重置时间基准，避免螺旋落后
                        next_t = time.perf_counter()
        except Exception as e:
            with self._lock:
                self._status.error = f"视频捕获错误: {e}"
                self._status.message = self._status.error
            self._notify()
            self._stop_event.set()

    @staticmethod
    def _resize_bgr(frame: np.ndarray, tw: int, th: int) -> np.ndarray:
        try:
            import cv2

            return cv2.resize(frame, (tw, th), interpolation=cv2.INTER_LINEAR)
        except Exception:
            # 简易最近邻 fallback
            h, w = frame.shape[:2]
            ys = (np.linspace(0, h - 1, th)).astype(np.int32)
            xs = (np.linspace(0, w - 1, tw)).astype(np.int32)
            return frame[ys][:, xs]

    # ------------------------------------------------------------------ audio
    @staticmethod
    def _soft_limit(samples: np.ndarray, ceiling: float = 0.98) -> np.ndarray:
        """
        软膝限幅：低电平几乎线性放大，仅对过冲峰值做平滑压缩，避免硬削波失真。
        thr 以下透明；thr~ceiling 用 tanh 软压缩。
        """
        x = np.asarray(samples, dtype=np.float32)
        thr = 0.85
        abs_x = np.abs(x)
        out = x
        mask = abs_x > thr
        if np.any(mask):
            out = x.copy()
            sign = np.sign(x[mask])
            excess = abs_x[mask] - thr
            span = max(1e-6, 1.0 - thr)
            compressed = thr + (ceiling - thr) * np.tanh(excess / span)
            out[mask] = sign * compressed
        return np.clip(out, -1.0, 1.0)

    @staticmethod
    def _to_stereo_f32(data) -> np.ndarray:
        arr = np.asarray(data, dtype=np.float32)
        if arr.ndim == 1:
            arr = arr.reshape(-1, 1)
        if arr.shape[1] == 1:
            arr = np.repeat(arr, 2, axis=1)
        elif arr.shape[1] > 2:
            arr = arr[:, :2]
        return arr

    # ------------------------------------------------------------------ audio level meter
    @staticmethod
    def _compute_level_sample(samples: np.ndarray) -> float:
        """从实际录入 PCM 计算标准化瞬时音量 0..1（RMS 为主、峰值为辅）。"""
        arr = np.asarray(samples, dtype=np.float32)
        if arr.size == 0:
            return 0.0
        peak = float(np.max(np.abs(arr)))
        if peak <= 1e-6:
            return 0.0
        rms = float(np.sqrt(float(np.mean(arr * arr))))
        raw = 0.35 * peak + 0.65 * min(1.0, rms * 3.0)
        return float(max(0.0, min(1.0, raw)))

    @staticmethod
    def _smooth_level(prev: float, new: float) -> float:
        """轻度平滑：攻击快（0.55）、释放慢（0.22），输入输出都钳制在 0..1。"""
        try:
            prev = max(0.0, min(1.0, float(prev)))
        except Exception:
            prev = 0.0
        try:
            new = max(0.0, min(1.0, float(new)))
        except Exception:
            new = 0.0
        if new >= prev:
            return prev + (new - prev) * 0.55
        return prev * 0.78 + new * 0.22

    def _note_audio_chunk(self, samples: Optional[np.ndarray], *, audible: bool = True) -> None:
        """音频线程在每次写入 PCM 后调用。只更新内部状态，不直接通知 UI；
        低频状态定时器（5Hz）随下一次 _notify 把音量带给界面，避免高频整窗重绘。
        暂停 / 无设备 / 静音块一律归零。"""
        if not audible or samples is None:
            new = 0.0
        else:
            new = self._compute_level_sample(samples)
        if new <= 0.0:
            self._level_smooth = 0.0
        else:
            self._level_smooth = self._smooth_level(self._level_smooth, new)
        with self._lock:
            self._status.audio_level = round(self._level_smooth, 4)

    def _audio_loop(self, config: RecorderConfig):
        sr = config.sample_rate
        channels = 2
        block = 2048
        frames_written = 0

        # 总音量叠乘到各路；限制合理范围防止极端设置
        master = float(np.clip(config.audio_gain, 0.5, 5.0))
        mic_g = float(np.clip(config.mic_gain * master, 0.0, 12.0))
        sys_g = float(np.clip(config.sys_gain * master, 0.0, 12.0))

        mic_stream = None
        sys_recorder = None
        sys_mic = None

        try:
            # 统一采样率打开麦/系统声；优先 48k，失败回退 44.1k
            want_mic = bool(config.include_mic and sd is not None)
            want_sys = bool(config.include_system and sc is not None)
            try_rates = []
            for r in (sr, 48000, 44100):
                if r not in try_rates:
                    try_rates.append(r)
            for try_sr in try_rates:
                mic_stream = None
                sys_recorder = None
                sys_mic = None
                if want_mic:
                    try:
                        mic_stream = sd.InputStream(
                            samplerate=try_sr,
                            channels=1,
                            dtype="float32",
                            blocksize=block,
                        )
                        mic_stream.start()
                    except Exception:
                        mic_stream = None
                if want_sys:
                    try:
                        speaker = sc.default_speaker()
                        sys_mic = sc.get_microphone(id=str(speaker.name), include_loopback=True)
                        sys_recorder = sys_mic.recorder(
                            samplerate=try_sr, channels=2, blocksize=block
                        )
                        sys_recorder.__enter__()
                    except Exception:
                        sys_recorder = None
                        try:
                            for m in sc.all_microphones(include_loopback=True):
                                if m.isloopback:
                                    sys_mic = m
                                    sys_recorder = m.recorder(
                                        samplerate=try_sr, channels=2, blocksize=block
                                    )
                                    sys_recorder.__enter__()
                                    break
                        except Exception:
                            sys_recorder = None
                # 至少一路成功即采用该采样率；全失败则清理后试下一采样率
                if mic_stream is not None or sys_recorder is not None:
                    sr = try_sr
                    break
                if mic_stream is not None:
                    try:
                        mic_stream.stop()
                        mic_stream.close()
                    except Exception:
                        pass
                    mic_stream = None
                if sys_recorder is not None:
                    try:
                        sys_recorder.__exit__(None, None, None)
                    except Exception:
                        pass
                    sys_recorder = None

            if mic_stream is None and sys_recorder is None:
                with self._lock:
                    self._status.audio_available = False
                    self._status.audio_level = 0.0
                    self._status.message = "录制中（音频设备不可用，仅画面）"
                self._notify()
                return

            # 至少一路设备真实打开：标记音频可用（音量仍只来自实际 PCM）
            with self._lock:
                self._status.audio_available = True

            with wave.open(self._audio_path, "wb") as wf:
                wf.setnchannels(channels)
                wf.setsampwidth(2)  # int16
                wf.setframerate(sr)

                while not self._stop_event.is_set():
                    if not self._pause_event.is_set():
                        # 暂停：音量立即归零（随后阻塞在 wait 上，不空转）
                        self._note_audio_chunk(None, audible=False)
                    self._pause_event.wait()
                    if self._stop_event.is_set():
                        break

                    mic_data = None
                    sys_data = None

                    if mic_stream is not None:
                        try:
                            data, _overflowed = mic_stream.read(block)
                            mic_data = self._to_stereo_f32(data) * mic_g
                        except Exception:
                            mic_data = None

                    if sys_recorder is not None:
                        try:
                            raw = sys_recorder.record(numframes=block)
                            sys_data = self._to_stereo_f32(raw) * sys_g
                        except Exception:
                            sys_data = None

                    if mic_data is None and sys_data is None:
                        mixed = np.zeros((block, 2), dtype=np.float32)
                    elif mic_data is None:
                        mixed = sys_data
                    elif sys_data is None:
                        mixed = mic_data
                    else:
                        n = min(len(mic_data), len(sys_data))
                        # 增益后相加；软限幅保护峰值，不再做 0.9 衰减
                        mixed = mic_data[:n] + sys_data[:n]

                    mixed = self._soft_limit(mixed)
                    # 音量来自即将写入文件的真实 PCM
                    self._note_audio_chunk(mixed, audible=True)
                    pcm = (mixed * 32767.0).astype(np.int16)
                    wf.writeframes(pcm.tobytes())
                    frames_written += len(pcm)

        except Exception as e:
            with self._lock:
                self._status.error = f"音频错误: {e}"
            self._notify()
        finally:
            self._note_audio_chunk(None, audible=False)
            if mic_stream is not None:
                try:
                    mic_stream.stop()
                    mic_stream.close()
                except Exception:
                    pass
            if sys_recorder is not None:
                try:
                    sys_recorder.__exit__(None, None, None)
                except Exception:
                    pass

    # ------------------------------------------------------------------ timer / finalize
    def _timer_loop(self):
        while not self._stop_event.is_set():
            if self._status.recording and not self._status.paused:
                elapsed = self._current_active_elapsed()
                with self._lock:
                    self._status.elapsed = max(0.0, elapsed)
                self._notify()
            time.sleep(0.2)

    def _finalize(self, output: str) -> None:
        """最终保存：
        1) 视频时间轴校正 —— 无论有无音频都执行。setpts 缩放到冻结的活动墙钟
           时长并重新编码（CFR 只复制不丢帧；抓帧偏多时直通时间戳保留全部帧）。
        2) 音频对齐 —— 异步重采样 + apad 尾部静音填充 + atrim 精确裁切到同一
           目标时长；绝不使用 -shortest 截断视频。
        3) 输出后再探测媒体时长，偏差超过 max(0.25s, 2/FPS) 判定保存失败。
        """
        ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
        video = self._video_path
        audio = self._audio_path
        if not video or not os.path.isfile(video) or os.path.getsize(video) < 100:
            raise RuntimeError("视频文件无效，录制可能过短或失败")

        fps = 30
        if self._config and self._config.fps:
            fps = max(5, min(60, int(self._config.fps)))
        target = self._target_duration()
        src_duration = self._probe_media_duration(video)
        scale = self._compute_timeline_scale(src_duration, target)

        has_audio = (
            audio
            and os.path.isfile(audio)
            and os.path.getsize(audio) > 44
            and self._config is not None
            and (self._config.include_mic or self._config.include_system)
        )

        startupinfo = None
        creationflags = 0
        if os.name == "nt":
            startupinfo = subprocess.STARTUPINFO()
            startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            creationflags = subprocess.CREATE_NO_WINDOW

        Path(output).parent.mkdir(parents=True, exist_ok=True)

        # ---- 阶段 1：视频时间轴校正（必须执行，与是否有音频无关）----
        if has_audio:
            base_dir = self._temp_dir or os.path.dirname(video)
            corrected = os.path.join(base_dir, "video_fixed.mp4")
            v0, v1 = 0.40, 0.68
        else:
            corrected = output
            v0, v1 = 0.40, 0.97
        cmd = [
            ffmpeg,
            "-y",
            "-i",
            video,
            "-vf",
            f"setpts={scale:.6f}*PTS",
            *self._video_sync_args(scale, fps),
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "23",
            "-pix_fmt",
            "yuv420p",
            "-t",
            f"{target:.3f}",
            "-movflags",
            "+faststart",
            "-progress",
            "pipe:1",
            "-nostats",
            corrected,
        ]
        rc, tail = self._run_ffmpeg_with_progress(
            cmd,
            target,
            v0,
            v1,
            "正在校正视频时间轴…",
            startupinfo=startupinfo,
            creationflags=creationflags,
        )
        if rc != 0 or not os.path.isfile(corrected) or os.path.getsize(corrected) < 100:
            raise RuntimeError(f"视频时间轴校正失败。{tail}")

        # ---- 阶段 2：音频异步重采样 + 尾部静音填充 + 精确裁切对齐 ----
        if has_audio:
            af = f"aresample=async=1:first_pts=0,apad,atrim=start=0:duration={target:.3f}"
            merge_cmd = [
                ffmpeg,
                "-y",
                "-i",
                corrected,
                "-i",
                audio,
                "-c:v",
                "copy",
                "-af",
                af,
                "-c:a",
                "aac",
                "-b:a",
                "256k",
                "-ac",
                "2",
                "-t",
                f"{target:.3f}",
                "-movflags",
                "+faststart",
                "-progress",
                "pipe:1",
                "-nostats",
                output,
            ]
            rc, tail = self._run_ffmpeg_with_progress(
                merge_cmd,
                target,
                0.68,
                0.98,
                "正在生成视频…",
                startupinfo=startupinfo,
                creationflags=creationflags,
            )
            if rc != 0 or not os.path.isfile(output):
                # 回退：保留已校正时间轴的无声视频
                import shutil

                try:
                    shutil.copy2(corrected, output)
                except Exception:
                    pass
                raise RuntimeError(f"音视频合并失败，已保存无声视频。{tail}")

        # ---- 阶段 3：输出完整性硬校验 ----
        actual = self._probe_media_duration(output)
        tolerance = self._duration_tolerance(fps)
        if actual <= 0:
            raise RuntimeError("无法探测输出视频时长，保存结果未通过完整性校验")
        if abs(actual - target) > tolerance:
            raise RuntimeError(
                f"时长校验失败：活动录制 {target:.2f} 秒，输出 {actual:.2f} 秒，"
                f"偏差超过容差 {tolerance:.2f} 秒，本次保存无效"
            )

    def _run_ffmpeg_with_progress(
        self,
        cmd: List[str],
        duration: float,
        p0: float,
        p1: float,
        label: str,
        *,
        startupinfo=None,
        creationflags: int = 0,
    ) -> Tuple[int, str]:
        """运行带 -progress pipe:1 的 ffmpeg，把 out_time 映射到 [p0, p1] 进度区间。
        返回 (returncode, stderr 尾部文本)。参数全部以列表传递，无 shell 拼接。"""
        self._set_progress(p0, label, finalizing=True)
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            startupinfo=startupinfo,
            creationflags=creationflags,
        )
        assert proc.stdout is not None
        assert proc.stderr is not None

        stderr_chunks: List[bytes] = []

        def _drain_stderr() -> None:
            try:
                while True:
                    chunk = proc.stderr.read(4096)
                    if not chunk:
                        break
                    stderr_chunks.append(chunk)
                    # 只保留末尾，避免超长录像 stderr 占满内存
                    if sum(len(c) for c in stderr_chunks) > 64_000:
                        data = b"".join(stderr_chunks)[-32_000:]
                        stderr_chunks.clear()
                        stderr_chunks.append(data)
            except Exception:
                pass

        err_thread = threading.Thread(target=_drain_stderr, daemon=True, name="ff-stderr")
        err_thread.start()

        last_p = p0
        denom = max(0.05, float(duration))
        try:
            for raw in proc.stdout:
                line = raw.decode("utf-8", errors="ignore").strip()
                if not line:
                    continue
                if line.startswith("out_time_ms="):
                    try:
                        ms = int(line.split("=", 1)[1].strip() or "0")
                    except ValueError:
                        continue
                    if ms < 0:
                        continue
                    frac = min(1.0, (ms / 1000.0) / denom)
                    p = p0 + (p1 - p0) * frac
                    if p - last_p >= 0.005 or frac >= 0.99:
                        last_p = p
                        pct = int(round(p * 100))
                        self._set_progress(p, f"{label} {pct}%", finalizing=True)
                elif line.startswith("out_time="):
                    # 备用：out_time=HH:MM:SS.micro
                    val = line.split("=", 1)[1].strip()
                    try:
                        parts = val.split(":")
                        if len(parts) == 3:
                            sec = float(parts[0]) * 3600 + float(parts[1]) * 60 + float(parts[2])
                            frac = min(1.0, sec / denom)
                            p = p0 + (p1 - p0) * frac
                            if p - last_p >= 0.005:
                                last_p = p
                                pct = int(round(p * 100))
                                self._set_progress(p, f"{label} {pct}%", finalizing=True)
                    except ValueError:
                        pass
                elif line == "progress=end":
                    self._set_progress(p1, f"{label} {int(round(p1 * 100))}%", finalizing=True)
        finally:
            try:
                proc.wait(timeout=300)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
                try:
                    proc.wait(timeout=5)
                except Exception:
                    pass
            err_thread.join(timeout=2)

        tail = b"".join(stderr_chunks).decode("utf-8", errors="ignore")[-400:]
        return int(proc.returncode or 0), tail

    def _cleanup_temp(self, keep_output: bool = True):
        import shutil

        if self._temp_dir and os.path.isdir(self._temp_dir):
            try:
                shutil.rmtree(self._temp_dir, ignore_errors=True)
            except Exception:
                pass
        self._temp_dir = None
        self._video_path = None
        self._audio_path = None

    def _notify(self):
        if self.on_status:
            try:
                self.on_status(self.status)
            except Exception:
                pass


def list_monitors() -> List[dict]:
    """返回显示器列表（mss 格式，index 从 1 起为单屏）。"""
    if mss is None:
        return []
    with mss.mss() as sct:
        result = []
        for i, m in enumerate(sct.monitors):
            result.append(
                {
                    "index": i,
                    "left": m["left"],
                    "top": m["top"],
                    "width": m["width"],
                    "height": m["height"],
                    "label": (
                        "全部显示器"
                        if i == 0
                        else f"显示器 {i} ({m['width']}×{m['height']})"
                    ),
                }
            )
        return result


def format_duration(seconds: float) -> str:
    s = int(max(0, seconds))
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    if h:
        return f"{h:02d}:{m:02d}:{sec:02d}"
    return f"{m:02d}:{sec:02d}"
