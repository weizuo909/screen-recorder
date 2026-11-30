from __future__ import annotations

import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import main  # noqa: E402
from main import FloatingRecorder  # noqa: E402


WORK_AREA = (-120, 40, 1920, 1080)


def _layout_probe() -> FloatingRecorder:
    app = FloatingRecorder.__new__(FloatingRecorder)
    app.ball = 44
    app.panel_w = 76
    app._timer_min_w = 76
    app.timer_font_size = 10
    app.scale = 1.0
    app._progress_h = 28
    app.tool = 28
    app.tool_gap = 4
    app._timer_h = 22
    app._stop_h = 24
    app._tool_ids = ["pen", "text", "arrow", "rect", "clear"]
    app._recording = False
    app._finalizing = False
    app._progress_above = False
    app._controls_below = False
    app._anchor_x = 0
    app._anchor_y = 0
    return app


def _assert_ball_at_anchor(app: FloatingRecorder, layout, anchor):
    ox, oy, width, height, local_x, local_y, _, _ = layout
    assert (ox + local_x, oy + local_y) == anchor
    assert ox >= WORK_AREA[0]
    assert oy >= WORK_AREA[1]
    assert ox + width <= WORK_AREA[2]
    assert oy + height <= WORK_AREA[3]


def test_ball_local_center_is_safe_without_initialized_tk_state():
    app = _layout_probe()
    assert "_ball_local" not in app.__dict__
    assert app._ball_local_center(76, 250) == (38, 228)

    app._finalizing = True
    assert app._ball_local_center(100, 72) == (50, 22)


def test_main_ball_reaches_all_four_work_area_edges_in_every_state(monkeypatch):
    app = _layout_probe()
    monkeypatch.setattr(main, "get_work_area", lambda: WORK_AREA)
    left, top, right, bottom = WORK_AREA
    half = app.ball // 2
    other = app.ball - half
    corners = (
        (left + half, top + half),
        (right - other, top + half),
        (left + half, bottom - other),
        (right - other, bottom - other),
    )

    for recording, finalizing in ((False, False), (True, False), (True, True)):
        app._recording = recording
        app._finalizing = finalizing
        for anchor in corners:
            app._anchor_x, app._anchor_y = anchor
            layout = app._compute_layout()
            _assert_ball_at_anchor(app, layout, anchor)
            ox, oy, _, _, local_x, local_y, _, _ = layout
            ball_box = (
                ox + local_x - half,
                oy + local_y - half,
                ox + local_x + other,
                oy + local_y + other,
            )
            if anchor[0] == left + half:
                assert ball_box[0] == left
            else:
                assert ball_box[2] == right
            if anchor[1] == top + half:
                assert ball_box[1] == top
            else:
                assert ball_box[3] == bottom


def test_controls_and_progress_flip_inward_without_moving_anchor(monkeypatch):
    app = _layout_probe()
    monkeypatch.setattr(main, "get_work_area", lambda: WORK_AREA)
    left, top, right, bottom = WORK_AREA
    half = app.ball // 2
    other = app.ball - half
    top_anchor = ((left + right) // 2, top + half)
    bottom_anchor = ((left + right) // 2, bottom - other)

    app._recording = True
    app._finalizing = False
    app._anchor_x, app._anchor_y = top_anchor
    top_recording = app._compute_layout()
    _assert_ball_at_anchor(app, top_recording, top_anchor)
    assert top_recording[7] is True

    app._anchor_x, app._anchor_y = bottom_anchor
    bottom_recording = app._compute_layout()
    _assert_ball_at_anchor(app, bottom_recording, bottom_anchor)
    assert bottom_recording[7] is False

    app._finalizing = True
    app._anchor_x, app._anchor_y = top_anchor
    top_finalizing = app._compute_layout()
    _assert_ball_at_anchor(app, top_finalizing, top_anchor)
    assert top_finalizing[6] is False

    app._anchor_x, app._anchor_y = bottom_anchor
    bottom_finalizing = app._compute_layout()
    _assert_ball_at_anchor(app, bottom_finalizing, bottom_anchor)
    assert bottom_finalizing[6] is True


def test_state_changes_preserve_same_anchor_near_bottom_right(monkeypatch):
    app = _layout_probe()
    monkeypatch.setattr(main, "get_work_area", lambda: WORK_AREA)
    anchor = (WORK_AREA[2] - app.ball, WORK_AREA[3] - app.ball)

    for recording, finalizing in ((False, False), (True, False), (True, True)):
        app._recording = recording
        app._finalizing = finalizing
        app._anchor_x, app._anchor_y = anchor
        _assert_ball_at_anchor(app, app._compute_layout(), anchor)
