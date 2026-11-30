from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import recorder  # noqa: E402
from recorder import RecorderStatus, ScreenRecorder  # noqa: E402


def _patch_clock(monkeypatch: pytest.MonkeyPatch, now: list) -> None:
    """只替换 recorder 模块内的 time 引用，不影响全局 time 模块。"""
    monkeypatch.setattr(
        recorder,
        "time",
        SimpleNamespace(perf_counter=lambda: now[0], sleep=lambda _s: None),
    )


# ------------------------------------------------------------------ status 字段


def test_status_audio_fields_default_and_copyable():
    st = RecorderStatus()
    assert st.audio_enabled is False
    assert st.audio_available is False
    assert st.audio_level == 0.0
    clone = RecorderStatus(**st.__dict__)
    assert clone.audio_enabled is False
    assert clone.audio_available is False
    assert clone.audio_level == 0.0


# ------------------------------------------------------------------ 冻结活动时长


def test_freeze_active_duration_excludes_all_pauses(monkeypatch):
    rec = ScreenRecorder()
    now = [1000.0]
    _patch_clock(monkeypatch, now)
    rec._start_time = now[0]
    rec._status.recording = True

    now[0] += 4.0  # 活动 4 秒
    rec._status.paused = True
    rec._pause_started = now[0]

    now[0] += 6.0  # 暂停 6 秒（不计入）
    frozen = rec._freeze_active_duration()
    assert frozen == pytest.approx(4.0)

    now[0] += 30.0  # 编码/保存耗时绝不再计入
    assert rec._target_duration() == pytest.approx(4.0)


def test_active_elapsed_accumulates_finished_pauses(monkeypatch):
    rec = ScreenRecorder()
    now = [500.0]
    _patch_clock(monkeypatch, now)
    rec._start_time = 500.0
    rec._pause_accum = 2.5  # 已完成的一次暂停
    now[0] = 512.5
    assert rec._current_active_elapsed() == pytest.approx(10.0)


def test_active_elapsed_never_negative(monkeypatch):
    rec = ScreenRecorder()
    now = [90.0]
    _patch_clock(monkeypatch, now)
    rec._start_time = 100.0
    rec._pause_accum = 50.0
    assert rec._current_active_elapsed() == 0.0


def test_target_duration_prefers_frozen_over_clock(monkeypatch):
    rec = ScreenRecorder()
    now = [42.0]
    _patch_clock(monkeypatch, now)
    rec._start_time = 40.0
    assert rec._target_duration() == pytest.approx(2.0)
    rec._frozen_duration = 7.5
    assert rec._target_duration() == pytest.approx(7.5)


# ------------------------------------------------------------------ 时间轴缩放 / 容差 / 探测


def test_timeline_scale_stretches_short_video_to_wallclock():
    # 真实故障：30FPS 声明下只抓到约 11FPS，10.004s 墙钟只有 3.63s 视频
    scale = ScreenRecorder._compute_timeline_scale(3.63, 10.004)
    assert scale == pytest.approx(10.004 / 3.63)
    assert scale > 2.5


def test_timeline_scale_bounds_and_invalid_input():
    assert ScreenRecorder._compute_timeline_scale(0.0, 10.0) == 1.0
    assert ScreenRecorder._compute_timeline_scale(-1.0, 10.0) == 1.0
    assert ScreenRecorder._compute_timeline_scale(5.0, 0.0) == 1.0
    # 钳制边界
    assert ScreenRecorder._compute_timeline_scale(100.0, 0.5) == 0.05
    assert ScreenRecorder._compute_timeline_scale(0.5, 100.0) == 20.0


def test_duration_tolerance_threshold():
    assert ScreenRecorder._duration_tolerance(30) == pytest.approx(0.25)
    assert ScreenRecorder._duration_tolerance(60) == pytest.approx(0.25)
    assert ScreenRecorder._duration_tolerance(8) == pytest.approx(0.25)
    assert ScreenRecorder._duration_tolerance(5) == pytest.approx(0.4)
    assert ScreenRecorder._duration_tolerance(0) == pytest.approx(0.25)


def test_video_sync_args_keep_all_frames():
    cfr = ScreenRecorder._video_sync_args(2.75, 30)
    assert cfr == ["-r", "30", "-vsync", "cfr"]
    assert ScreenRecorder._video_sync_args(1.0, 24) == ["-r", "24", "-vsync", "cfr"]
    # 抓帧偏多：直通时间戳，绝不为凑时长丢帧
    assert ScreenRecorder._video_sync_args(0.5, 30) == ["-vsync", "passthrough"]


def test_parse_ffmpeg_duration_variants():
    text = (
        "Input #0, mov,mp4,m4a,3gp,3g2,mj2, from 'v.mp4':\n"
        "  Duration: 00:00:10.04, start: 0.000000, bitrate: 500 kb/s\n"
    )
    assert ScreenRecorder._parse_ffmpeg_duration(text) == pytest.approx(10.04)
    assert ScreenRecorder._parse_ffmpeg_duration("  Duration: 01:02:03.50, start: 0.0") == pytest.approx(3723.5)
    assert ScreenRecorder._parse_ffmpeg_duration("Duration: N/A") == 0.0
    assert ScreenRecorder._parse_ffmpeg_duration("") == 0.0


def test_probe_media_duration_handles_missing_file(tmp_path):
    assert ScreenRecorder._probe_media_duration(str(tmp_path / "nope.mp4")) == 0.0
    assert ScreenRecorder._probe_media_duration("") == 0.0


# ------------------------------------------------------------------ 音量归一化 / 平滑 / 归零


def test_level_sample_silence_loud_and_bounds():
    silence = np.zeros((2048, 2), dtype=np.float32)
    assert ScreenRecorder._compute_level_sample(silence) == 0.0

    full = np.ones((2048, 2), dtype=np.float32)
    assert ScreenRecorder._compute_level_sample(full) == pytest.approx(1.0)

    t = np.arange(4096, dtype=np.float32) / 48000.0
    tone = (0.1 * np.sin(2.0 * np.pi * 440.0 * t)).astype(np.float32).reshape(-1, 1)
    level = ScreenRecorder._compute_level_sample(tone)
    assert 0.05 < level < 0.6

    empty = np.zeros((0,), dtype=np.float32)
    assert ScreenRecorder._compute_level_sample(empty) == 0.0


def test_smooth_level_attack_release_and_clamps():
    up = ScreenRecorder._smooth_level(0.0, 1.0)
    assert 0.4 < up < 0.7  # 快速攻击
    assert ScreenRecorder._smooth_level(up, 1.0) > up

    down = ScreenRecorder._smooth_level(1.0, 0.0)
    assert 0.5 < down < 1.0  # 慢速释放

    clamped = ScreenRecorder._smooth_level(9.0, -9.0)
    assert 0.0 <= clamped <= 1.0
    assert ScreenRecorder._smooth_level(0.0, 0.0) == 0.0


def test_note_audio_chunk_zeroes_on_pause_or_no_audio():
    rec = ScreenRecorder()
    loud = np.full((2048, 2), 0.8, dtype=np.float32)

    rec._note_audio_chunk(loud, audible=True)
    assert rec.status.audio_level > 0.0

    # 暂停 / 无音频：立即归零
    rec._note_audio_chunk(None, audible=False)
    assert rec.status.audio_level == 0.0

    # 恢复后有声，再收到静音块同样归零
    rec._note_audio_chunk(loud, audible=True)
    assert rec.status.audio_level > 0.0
    rec._note_audio_chunk(np.zeros((2048, 2), dtype=np.float32), audible=True)
    assert rec.status.audio_level == 0.0


def test_note_audio_chunk_updates_status_under_lock():
    rec = ScreenRecorder()
    chunk = np.full((1024, 2), 0.5, dtype=np.float32)
    rec._note_audio_chunk(chunk, audible=True)
    first = rec.status.audio_level
    rec._note_audio_chunk(chunk, audible=True)
    second = rec.status.audio_level
    assert 0.0 < first < second <= 1.0  # 平滑爬升
