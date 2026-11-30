from __future__ import annotations

import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from pearl_art import FRAMES, get_orb_image  # noqa: E402


def test_start_and_pause_icons_have_subtle_animation_frames():
    for kind in ("idle", "recording", "paused", "stop_save"):
        first = get_orb_image(64, kind, animation_frame=0)
        later = get_orb_image(64, kind, animation_frame=4)

        assert first.size == (64, 64)
        assert later.size == (64, 64)
        assert first.mode == "RGBA"
        assert first.tobytes() != later.tobytes()


def test_control_animation_keeps_alpha_and_symbol_geometry_stable():
    for kind in ("idle", "recording", "paused", "stop_save"):
        frames = [
            get_orb_image(64, kind, animation_frame=frame)
            for frame in range(FRAMES)
        ]
        alpha_masks = [image.getchannel("A").tobytes() for image in frames]
        white_symbols = [
            bytes(
                1 if a >= 250 and r >= 250 and g >= 250 and b >= 250 else 0
                for r, g, b, a in image.get_flattened_data()
            )
            for image in frames
        ]

        assert len(set(alpha_masks)) == 1
        assert len(set(white_symbols)) == 1


def test_every_icon_uses_binary_alpha_without_dark_edge_pixels():
    kinds = (
        "idle",
        "recording",
        "paused",
        "stop_save",
        "finalizing",
        "tool_pen",
        "tool_text",
        "tool_arrow",
        "tool_rect",
        "tool_clear",
    )
    for kind in kinds:
        for frame in range(FRAMES):
            image = get_orb_image(64, kind, animation_frame=frame)
            pixels = list(image.get_flattened_data())

            assert {a for _, _, _, a in pixels} <= {0, 255}
            assert not any(
                a > 0 and (r, g, b) == (1, 1, 1)
                for r, g, b, a in pixels
            )

            width, height = image.size
            for y in range(height):
                for x in range(width):
                    r, g, b, a = image.getpixel((x, y))
                    if a != 255:
                        continue
                    neighbors = (
                        (x - 1, y),
                        (x + 1, y),
                        (x, y - 1),
                        (x, y + 1),
                    )
                    if any(
                        0 <= nx < width
                        and 0 <= ny < height
                        and image.getpixel((nx, ny))[3] == 0
                        for nx, ny in neighbors
                    ):
                        assert max(r, g, b) >= 96


def test_finalizing_icon_is_visually_stable_while_progress_updates():
    frames = [get_orb_image(64, "finalizing", animation_frame=i) for i in range(FRAMES)]
    assert len({frame.tobytes() for frame in frames}) == 1


def test_main_controls_keep_clean_binary_edges_at_common_windows_dpi_sizes():
    # main.py 的主球物理尺寸：96/120/144/192 DPI -> 44/50/60/80 px。
    for size in (44, 50, 60, 80):
        for kind in ("idle", "recording", "paused", "stop_save", "finalizing"):
            image = get_orb_image(size, kind, animation_frame=4)
            alpha = set(image.getchannel("A").get_flattened_data())
            assert image.size == (size, size)
            assert alpha <= {0, 255}
