# -*- coding: utf-8 -*-
"""生成屏幕录制工具 Logo / ICO"""

import math
from pathlib import Path

from PIL import Image, ImageDraw


def create_logo(size: int = 512) -> Image.Image:
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)

    # 深色圆形底
    margin = size // 32
    d.ellipse([margin, margin, size - margin, size - margin], fill=(15, 23, 42, 255))
    m2 = size // 11
    d.ellipse([m2, m2, size - m2, size - m2], fill=(17, 24, 39, 255))

    cx, cy = size // 2, size // 2

    # 屏幕外框
    sw, sh = size * 0.52, size * 0.36
    left, top = cx - sw / 2, cy - sh / 2 - size * 0.04
    right, bottom = cx + sw / 2, cy + sh / 2 - size * 0.04
    radius = size * 0.05
    # 外框
    d.rounded_rectangle(
        [left, top, right, bottom],
        radius=radius,
        fill=(30, 41, 59, 255),
        outline=(56, 189, 248, 255),
        width=max(3, size // 48),
    )
    # 屏幕内容
    inset = size * 0.03
    d.rounded_rectangle(
        [left + inset, top + inset, right - inset, bottom - inset],
        radius=radius * 0.6,
        fill=(8, 47, 73, 255),
    )

    # 波形线条（录制感）
    wave_col = (56, 189, 248, 255)
    base_y = (top + bottom) / 2
    points = []
    steps = 28
    for i in range(steps + 1):
        t = i / steps
        x = left + inset * 1.6 + t * (sw - inset * 3.2)
        amp = size * 0.06 * (0.4 + 0.6 * math.sin(t * math.pi))
        y = base_y + math.sin(t * math.pi * 3.2) * amp
        points.append((x, y))
    if len(points) >= 2:
        d.line(points, fill=wave_col, width=max(3, size // 64), joint="curve")

    # 底座
    stand_w = size * 0.12
    stand_h = size * 0.04
    d.rectangle(
        [cx - stand_w / 2, bottom - 1, cx + stand_w / 2, bottom + stand_h],
        fill=(51, 65, 85, 255),
    )
    base_w = size * 0.28
    d.rounded_rectangle(
        [cx - base_w / 2, bottom + stand_h - 2, cx + base_w / 2, bottom + stand_h + size * 0.035],
        radius=size * 0.01,
        fill=(71, 85, 105, 255),
    )

    # 录制红点
    rr = size * 0.075
    rx = cx + sw * 0.28
    ry = cy - sh * 0.42
    d.ellipse([rx - rr, ry - rr, rx + rr, ry + rr], fill=(244, 63, 94, 255))
    # 高光
    hr = rr * 0.35
    d.ellipse(
        [rx - rr * 0.45, ry - rr * 0.55, rx - rr * 0.45 + hr, ry - rr * 0.55 + hr],
        fill=(254, 202, 202, 180),
    )

    return img


def save_all(out_dir: Path):
    out_dir.mkdir(parents=True, exist_ok=True)
    logo = create_logo(512)
    png_path = out_dir / "logo.png"
    logo.save(png_path, "PNG")

    sizes = [16, 24, 32, 48, 64, 128, 256]
    icons = [create_logo(s) for s in sizes]
    ico_path = out_dir / "logo.ico"
    icons[-1].save(
        ico_path,
        format="ICO",
        sizes=[(s, s) for s in sizes],
        append_images=icons[:-1],
    )
    create_logo(64).save(out_dir / "tray.png", "PNG")
    print(f"Saved: {png_path}")
    print(f"Saved: {ico_path}")


if __name__ == "__main__":
    save_all(Path(__file__).resolve().parent / "assets")
