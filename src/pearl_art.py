# -*- coding: utf-8 -*-
"""
现代扁平风格悬浮球图标（零黑边 · 高 DPI）。

设计约束：
- 圆外完全透明：无投影、无光晕、无任何暗色半透明像素。
- 严格二值 alpha：最终输出 alpha 只能是 {0, 255}。Tk/Windows 色键透明
  只删除完全相等的像素，1..254 的半透明边缘会先与近黑画布合成而产生黑边，
  因此在最终物理像素尺寸落地后对 alpha 做稳定阈值化；边缘像素 RGB 取自
  按钮自身亮色，永不发黑。
- 超采样 SS=8 保证内部符号边缘平滑；外轮廓、符号坐标与符号尺寸按最终
  物理像素整数对齐，所有动画帧完全一致。
- 动效只调制按钮内部亮度/高光强度；禁止外投影、外发光、暗色半透明描边。
- 视觉语义：开始/继续=清爽绿色；录制中暂停主球=温和琥珀色（避免与停止
  保存的红色混淆）；停止保存=明确红色 + 居中白色方块；finalizing=稳定蓝色。
- 通过 lru_cache 预渲染有限帧（FRAMES 个相位）并复用。
"""

from __future__ import annotations

import math
from functools import lru_cache
from typing import Optional, Tuple

from PIL import Image, ImageDraw, ImageFont

SS = 8  # 超采样倍数
FRAMES = 12  # 预渲染动画帧数（与 main.py 的 _animation_frame 周期一致）
MARGIN = 1  # 圆外仅保留 1 个最终像素的透明边

# 主球配色（明亮、扁平、无玻璃感）
G_RED = (234, 67, 53)
G_BLUE = (66, 133, 244)
G_SURFACE = (241, 243, 244)
G_WHITE = (255, 255, 255)
G_INK = (32, 33, 36)

PLAY_TOP = (46, 198, 128)
PLAY_BOTTOM = (10, 148, 96)
# 录制中的暂停主球：温和琥珀色，与「结束保存」的红色明确区分
PAUSE_TOP = (251, 173, 60)
PAUSE_BOTTOM = (240, 126, 24)
# 停止保存：明确红色
STOP_TOP = (234, 67, 53)
STOP_BOTTOM = (197, 34, 31)
# 生成中：稳定蓝色
FINAL_TOP = (66, 133, 244)
FINAL_BOTTOM = (26, 115, 232)


def _font(size: int, bold: bool = False) -> ImageFont.ImageFont:
    candidates = [
        "C:/Windows/Fonts/segoeui.ttf",
        "C:/Windows/Fonts/seguisb.ttf" if bold else "C:/Windows/Fonts/segoeui.ttf",
        "C:/Windows/Fonts/msyh.ttc",
        "C:/Windows/Fonts/arial.ttf",
    ]
    for p in candidates:
        try:
            return ImageFont.truetype(p, size)
        except Exception:
            continue
    return ImageFont.load_default()


def _lerp(a: Tuple[int, int, int], b: Tuple[int, int, int], t: float) -> Tuple[int, int, int]:
    return tuple(int(round(a[i] * (1.0 - t) + b[i] * t)) for i in range(3))


def _brighten(rgb: Tuple[int, int, int], f: float) -> Tuple[int, int, int]:
    return tuple(min(255, max(2, int(round(c * f)))) for c in rgb)


def _gradient_rgb(S: int, top: Tuple[int, int, int], bottom: Tuple[int, int, int]) -> Image.Image:
    """整幅不透明竖向渐变（圆外区域随后由 mask 裁掉，边缘 RGB 保持按钮亮色）。"""
    img = Image.new("RGB", (S, S))
    d = ImageDraw.Draw(img)
    span = max(1, S - 1)
    for y in range(S):
        d.line((0, y, S, y), fill=_lerp(top, bottom, y / span))
    return img


def _circle_mask(S: int, m: int) -> Image.Image:
    """唯一 alpha 来源：所有 kind、所有帧共用同一圆形边界。"""
    mask = Image.new("L", (S, S), 0)
    ImageDraw.Draw(mask).ellipse([m, m, S - 1 - m, S - 1 - m], fill=255)
    return mask


def _composite_opaque(base_rgb: Image.Image, overlay: Image.Image) -> Image.Image:
    """把带 alpha 的内部装饰合成到不透明底上，结果仍完全不透明。"""
    return Image.alpha_composite(base_rgb.convert("RGBA"), overlay).convert("RGB")


def _finish(rgb: Image.Image, S: int, size: int, m: int) -> Image.Image:
    """RGB / alpha 分离缩放 + 严格二值 alpha。

    先在超采样分辨率下用 LANCZOS 缩到最终物理像素尺寸，再对 alpha 做稳定
    阈值化：输出 alpha 只能是 {0, 255}，Tk 色键透明下不存在半透明边缘，
    因此不会与近黑画布混合成黑边；alpha=255 的边缘像素 RGB 仍是按钮亮色。
    """
    mask = _circle_mask(S, m)
    rgb_s = rgb.resize((size, size), Image.Resampling.LANCZOS)
    mask_s = mask.resize((size, size), Image.Resampling.LANCZOS)
    mask_s = mask_s.point(lambda v: 255 if v >= 128 else 0)
    r, g, b = rgb_s.split()
    return Image.merge("RGBA", (r, g, b, mask_s))


def _decorate_control(rgb: Image.Image, S: int, m: int, pulse: float) -> Image.Image:
    """按钮内部的轻微层次：顶部高光弧 + 底部微压暗 + 细内描边。

    只随 pulse 改变内部亮度；绝不触碰外轮廓与 alpha 边界。
    """
    ov = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(ov)
    hi_alpha = int(44 + 18 * pulse)
    d.arc(
        [m + SS, m + SS, S - m - SS, S // 2 + m],
        200,
        340,
        fill=(255, 255, 255, hi_alpha),
        width=max(SS, S // 30),
    )
    d.arc(
        [m + SS, S // 2, S - m - SS, S - m - SS],
        20,
        160,
        fill=(0, 0, 0, int(20 + 8 * pulse)),
        width=max(SS, S // 36),
    )
    d.ellipse(
        [m, m, S - 1 - m, S - 1 - m],
        outline=(255, 255, 255, 56),
        width=max(2, S // 48),
    )
    return _composite_opaque(rgb, ov)


def _draw_play(d: ImageDraw.ImageDraw, S: int, size: int) -> None:
    """白色播放三角：光学居中（几何中心固定右移 1 个最终像素），全帧坐标一致。"""
    h = size * 0.30
    w = size * 0.26
    cx = size / 2 + 1.0
    cy = size / 2
    pts = [
        ((cx - w * 0.5) * SS, (cy - h * 0.5) * SS),
        ((cx - w * 0.5) * SS, (cy + h * 0.5) * SS),
        ((cx + w * 0.5) * SS, cy * SS),
    ]
    d.polygon(pts, fill=G_WHITE)


def _draw_pause(d: ImageDraw.ImageDraw, S: int, size: int) -> None:
    """白色双竖条：最终像素偶数对称，两条宽高完全相同，视觉中心严格在球心。"""
    bw = max(2, int(round(size * 0.10)))
    gap = max(2, int(round(size * 0.09)))
    total = 2 * bw + gap
    if (size - total) % 2:
        gap += 1
        total += 1
    left = (size - total) // 2
    bh = max(4, int(round(size * 0.34)))
    top = (size - bh) // 2
    rad = (bw * SS) // 2
    for x0 in (left, left + bw + gap):
        d.rounded_rectangle(
            [x0 * SS, top * SS, (x0 + bw) * SS - 1, (top + bh) * SS - 1],
            radius=rad,
            fill=G_WHITE,
        )


def _draw_stop(d: ImageDraw.ImageDraw, S: int, size: int) -> None:
    """白色停止方块：边长按最终物理像素取偶数，四边留白完全一致、严格居中。"""
    side = max(6, int(round(size * 0.36)))
    if (size - side) % 2:
        side += 1
    x0 = (size - side) // 2
    y0 = (size - side) // 2
    rad = max(SS, (side * SS) // 10)
    d.rounded_rectangle(
        [x0 * SS, y0 * SS, (x0 + side) * SS - 1, (y0 + side) * SS - 1],
        radius=rad,
        fill=G_WHITE,
    )


def _flat_tool_base(S: int, m: int, bg: Tuple[int, int, int], rim: Tuple[int, int, int]) -> tuple:
    rgb = Image.new("RGB", (S, S), bg)
    d = ImageDraw.Draw(rgb)
    d.ellipse([m, m, S - 1 - m, S - 1 - m], outline=rim, width=max(SS, S // 36))
    return rgb, d


def render_orb(
    size: int,
    kind: str = "idle",
    core_rgb: Optional[Tuple[int, int, int]] = None,
    selected: bool = False,
    animation_frame: int = 0,
) -> Image.Image:
    size = max(18, int(size))
    S = size * SS
    m = MARGIN * SS
    phase = (int(animation_frame) % FRAMES) / FRAMES * math.tau
    pulse = (math.sin(phase) + 1.0) / 2.0

    if kind in ("idle", "paused", "recording", "stop_save", "finalizing"):
        # 开始 / 继续 / 暂停 / 停止保存 / 生成中：扁平渐变 + 仅内部亮度呼吸
        glow = 0.97 + 0.06 * pulse
        if kind == "recording":
            top = _brighten(PAUSE_TOP, glow)
            bottom = _brighten(PAUSE_BOTTOM, glow)
        elif kind == "stop_save":
            top = _brighten(STOP_TOP, glow)
            bottom = _brighten(STOP_BOTTOM, glow)
        elif kind == "finalizing":
            # 生成中为稳定蓝色：不做帧间呼吸，12 帧逐字节一致
            top, bottom = FINAL_TOP, FINAL_BOTTOM
        else:
            top = _brighten(PLAY_TOP, glow)
            bottom = _brighten(PLAY_BOTTOM, glow)
        rgb = _gradient_rgb(S, top, bottom)
        rgb = _decorate_control(rgb, S, m, 0.5 if kind == "finalizing" else pulse)
        d = ImageDraw.Draw(rgb)
        if kind == "recording":
            _draw_pause(d, S, size)
        elif kind == "stop_save":
            _draw_stop(d, S, size)
        elif kind == "finalizing":
            # 白色进度环：缺口朝上，静态稳定
            lw = max(2, int(round(size * 0.10)))
            r = int(round(size * 0.26))
            cx = size // 2
            cy = size // 2
            d.arc(
                [(cx - r) * SS, (cy - r) * SS, (cx + r) * SS - 1, (cy + r) * SS - 1],
                -65,
                245,
                fill=G_WHITE,
                width=lw * SS,
            )
        else:
            _draw_play(d, S, size)
        return _finish(rgb, S, size, m)

    # ---- 标注工具图标（静态，无帧间变化，圆外同样零阴影）----
    if kind == "tool_pen":
        bg = G_BLUE if selected else G_SURFACE
        rim = (26, 115, 232) if selected else (218, 220, 224)
        rgb, d = _flat_tool_base(S, m, bg, rim)
        core = core_rgb or G_RED
        cr = int(S * 0.22)
        cx = cy = S // 2
        d.ellipse(
            [cx - cr, cy - cr, cx + cr, cy + cr],
            fill=core,
            outline=G_WHITE,
            width=max(SS, S // 50),
        )
        return _finish(rgb, S, size, m)

    if kind == "tool_text":
        bg = G_BLUE if selected else G_SURFACE
        rim = (26, 115, 232) if selected else (218, 220, 224)
        rgb, d = _flat_tool_base(S, m, bg, rim)
        font = _font(max(10, S // 2), bold=True)
        text = "T"
        bbox = d.textbbox((0, 0), text, font=font)
        tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
        color = G_WHITE if selected else G_INK
        d.text(
            ((S - tw) / 2 - bbox[0], (S - th) / 2 - bbox[1] - S * 0.03),
            text,
            fill=color,
            font=font,
        )
        return _finish(rgb, S, size, m)

    if kind == "tool_arrow":
        bg = G_BLUE if selected else G_SURFACE
        rim = (26, 115, 232) if selected else (218, 220, 224)
        ink = G_WHITE if selected else G_INK
        rgb, d = _flat_tool_base(S, m, bg, rim)
        lw = max(SS, S // 18)
        x0, y0 = int(S * 0.28), int(S * 0.68)
        x1, y1 = int(S * 0.72), int(S * 0.32)
        d.line([x0, y0, x1, y1], fill=ink, width=lw)
        ang = math.atan2(y1 - y0, x1 - x0)
        head = S * 0.16
        p1 = (x1 + head * math.cos(ang + 2.5), y1 + head * math.sin(ang + 2.5))
        p2 = (x1 + head * math.cos(ang - 2.5), y1 + head * math.sin(ang - 2.5))
        d.polygon([x1, y1, p1[0], p1[1], p2[0], p2[1]], fill=ink)
        return _finish(rgb, S, size, m)

    if kind == "tool_rect":
        bg = G_BLUE if selected else G_SURFACE
        rim = (26, 115, 232) if selected else (218, 220, 224)
        ink = G_WHITE if selected else G_INK
        rgb, d = _flat_tool_base(S, m, bg, rim)
        m2 = int(S * 0.30)
        d.rectangle([m2, m2, S - m2, S - m2], outline=ink, width=max(SS, S // 16))
        return _finish(rgb, S, size, m)

    if kind == "tool_clear":
        rgb, d = _flat_tool_base(S, m, G_SURFACE, (218, 220, 224))
        ink = G_RED
        lw = max(SS, S // 22)
        lid_y = int(S * 0.32)
        d.line([int(S * 0.30), lid_y, int(S * 0.70), lid_y], fill=ink, width=lw)
        d.line([int(S * 0.40), int(S * 0.26), int(S * 0.60), int(S * 0.26)], fill=ink, width=lw)
        body = [
            int(S * 0.34), int(S * 0.36),
            int(S * 0.66), int(S * 0.36),
            int(S * 0.62), int(S * 0.72),
            int(S * 0.38), int(S * 0.72),
        ]
        d.line(body[0:4], fill=ink, width=lw)
        d.line([body[2], body[3], body[4], body[5]], fill=ink, width=lw)
        d.line([body[4], body[5], body[6], body[7]], fill=ink, width=lw)
        d.line([body[6], body[7], body[0], body[1]], fill=ink, width=lw)
        for fx in (0.44, 0.50, 0.56):
            d.line(
                [int(S * fx), int(S * 0.42), int(S * fx), int(S * 0.66)],
                fill=ink,
                width=max(SS, lw - 1),
            )
        return _finish(rgb, S, size, m)

    rgb = Image.new("RGB", (S, S), G_SURFACE)
    return _finish(rgb, S, size, m)


@lru_cache(maxsize=256)
def get_orb_image(
    size: int,
    kind: str,
    core_hex: str = "",
    selected: bool = False,
    animation_frame: int = 0,
) -> Image.Image:
    """有限帧缓存：size × kind × 颜色 × 选中态 × FRAMES 相位，全部预渲染复用。"""
    core = None
    if core_hex:
        h = core_hex.lstrip("#")
        if len(h) >= 6:
            core = (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))
    return render_orb(
        size,
        kind=kind,
        core_rgb=core,
        selected=selected,
        animation_frame=int(animation_frame) % FRAMES,
    )
