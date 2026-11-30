from __future__ import annotations

import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from main import FloatingRecorder  # noqa: E402


def _ui_probe(**overrides) -> FloatingRecorder:
    """不创建 Tk 窗口的 UI 逻辑探针（纯几何/映射方法不依赖活动 Tk）。"""
    app = FloatingRecorder.__new__(FloatingRecorder)
    app.scale = 1.0
    app._paused = False
    app._audio_enabled = True
    app._audio_available = True
    app._audio_level = 0.0
    for key, value in overrides.items():
        setattr(app, key, value)
    return app


# ------------------------------------------------------------------ 音量 -> 竖条高度映射


def test_audio_bar_heights_respect_bounds():
    app = _ui_probe()
    min_h = 2
    max_h = 20

    silent = app._audio_bar_heights(0.0, max_h)
    assert silent == [min_h, min_h, min_h]

    loud = app._audio_bar_heights(1.0, max_h)
    assert max(loud) == max_h
    assert all(min_h <= h <= max_h for h in loud)
    assert loud == sorted(loud)  # 0.55 / 0.85 / 1.0 单调

    half = app._audio_bar_heights(0.5, max_h)
    assert all(min_h <= h <= max_h for h in half)
    assert all(s <= h <= loud_h for s, h, loud_h in zip(silent, half, loud))

    # 非法输入钳制：绝不溢出、绝不反转
    assert app._audio_bar_heights(2.5, max_h) == loud
    assert app._audio_bar_heights(-1.0, max_h) == silent
    assert app._audio_bar_heights(float("nan"), max_h) == silent


# ------------------------------------------------------------------ 音量展示门槛（启用/可用/暂停）


def test_audio_meter_level_zero_when_disabled_or_paused():
    assert _ui_probe(_audio_level=0.9)._audio_meter_level() == pytest.approx(0.9)
    assert _ui_probe(_audio_level=0.9, _audio_available=False)._audio_meter_level() == 0.0
    assert _ui_probe(_audio_level=0.9, _audio_enabled=False)._audio_meter_level() == 0.0
    assert _ui_probe(_audio_level=0.9, _paused=True)._audio_meter_level() == 0.0
    assert _ui_probe(_audio_level=5.0)._audio_meter_level() == pytest.approx(1.0)
    assert _ui_probe(_audio_level=-1.0)._audio_meter_level() == 0.0


@pytest.mark.parametrize('value', [float('nan'), float('inf'), float('-inf')])
def test_nonfinite_audio_never_looks_like_live_sound(value):
    app = _ui_probe(_audio_level=value)
    assert app._audio_meter_level() == 0.0
    assert app._audio_bar_heights(value, 20) == [2, 2, 2]


# ------------------------------------------------------------------ 胶囊内布局：不溢出、不遮挡、中心稳定


def test_audio_meter_layout_stays_inside_pill():
    app = _ui_probe(_audio_level=1.0)
    pill = (4, 4, 140, 30)
    items = app._audio_meter_layout(pill)
    assert len(items) == 3

    px1, py1, px2, py2 = pill
    for xc, y0, y1, color, bar_w in items:
        assert px1 < xc - bar_w / 2
        assert xc + bar_w / 2 < px2
        assert py1 <= y0 <= y1 <= py2
        assert color == "#34D399"

    # 左到右排列且互不重叠
    for a, b in zip(items, items[1:]):
        assert b[0] > a[0]
        assert (b[0] - b[4] / 2) >= (a[0] + a[4] / 2)


def test_audio_meter_geometry_center_is_stable_across_levels():
    pill = (4, 4, 140, 30)
    loud = _ui_probe(_audio_level=1.0)._audio_meter_layout(pill)
    quiet = _ui_probe(_audio_level=0.2)._audio_meter_layout(pill)
    silent = _ui_probe(_audio_level=0.0)._audio_meter_layout(pill)

    # 水平位置与垂直中心与音量无关：状态切换不跳位
    assert [it[0] for it in loud] == [it[0] for it in quiet] == [it[0] for it in silent]
    for a, b in zip(loud, silent):
        assert (a[1] + a[2]) / 2 == (b[1] + b[2]) / 2
    # 音量只体现在高度上
    assert all((a[2] - a[1]) >= (b[2] - b[1]) for a, b in zip(loud, silent))


def test_audio_meter_disabled_state_is_static_and_gray():
    pill = (4, 4, 140, 30)
    disabled = _ui_probe(_audio_enabled=False, _audio_level=1.0)._audio_meter_layout(pill)
    assert all(it[3] == "#5F6368" for it in disabled)
    assert all((it[2] - it[1]) <= 4 for it in disabled)  # 最小静止高度

    unavailable = _ui_probe(_audio_available=False, _audio_level=1.0)._audio_meter_layout(pill)
    assert all(it[3] == "#5F6368" for it in unavailable)
    assert all((it[2] - it[1]) <= 4 for it in unavailable)


def test_audio_meter_scales_with_dpi():
    pill = (6, 6, 220, 44)
    hd = _ui_probe(scale=2.0, _audio_level=1.0)._audio_meter_layout(pill)
    assert len(hd) == 3
    px1, py1, px2, py2 = pill
    for xc, y0, y1, _color, bar_w in hd:
        assert bar_w >= 4  # 2px * 2.0 scale
        assert px1 < xc - bar_w / 2 and xc + bar_w / 2 < px2
        assert py1 <= y0 <= y1 <= py2
