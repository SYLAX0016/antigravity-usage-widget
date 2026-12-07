"""Reproducible brand asset and Windows icon generator for Antigravity Usage.

Generates all runtime and repository brand assets from ``assets/icon_1024.png``
using Pillow only:
  - ``assets/app.ico`` with layers 16, 24, 32, 48, 64, 128, 256 px
    (16 px and 24 px are geometrically redrawn in high contrast for crisp
    Windows taskbar and system tray legibility).
  - ``assets/header_icon_14.png`` and ``assets/header_icon_28.png``
    (transparent geometric isotipo for the widget header at 1x and 2x DPI).
  - ``assets/social-preview.png`` (1280x640 minimalist dark banner for GitHub).

If ``assets/icon_1024.png`` does not exist yet (or ``--regenerate-master`` is
passed), the script also deterministically renders the 1024x1024 master mark.
"""

from __future__ import annotations

import argparse
import math
import os
from pathlib import Path
from PIL import Image, ImageDraw, ImageFilter, ImageFont

LANCZOS = Image.Resampling.LANCZOS

ICO_SIZES: tuple[int, ...] = (16, 24, 32, 48, 64, 128, 256)

# Brand palette aligned with the desktop widget (#1F2023 surface, #5EA84F quota rings)
BG_DARK = (31, 32, 35)          # #1F2023
BG_TOP = (41, 43, 49)           # #292B31 subtle elevated top
BG_BOTTOM = (22, 23, 26)        # #16171A subtle grounded base
RIM_COLOR = (74, 79, 88, 165)   # crisp hairline squircle border
TRACK_COLOR = (60, 64, 72, 235) # #3C4048
TRACK_TRAY = (68, 73, 82, 240)  # slightly brighter track for 16/24px legibility

GREEN = (94, 168, 79)           # #5EA84F
GREEN_HI = (108, 198, 88)       # high-contrast tray green
TEAL = (48, 196, 152)           # #30C498
CYAN = (44, 211, 216)           # #2CD3D8
CYAN_HI = (56, 232, 236)        # high-contrast tray cyan
MINT_BRIGHT = (196, 252, 246)   # levitating core highlight
AMBER = (217, 155, 38)          # #D99B26 (for illustrative social card)


def _lerp_rgb(
    c1: tuple[int, int, int],
    c2: tuple[int, int, int],
    t: float,
) -> tuple[int, int, int]:
    t = max(0.0, min(1.0, t))
    return (
        int(round(c1[0] + (c2[0] - c1[0]) * t)),
        int(round(c1[1] + (c2[1] - c1[1]) * t)),
        int(round(c1[2] + (c2[2] - c1[2]) * t)),
    )


def _draw_squircle_base(size: int, pad_ratio: float = 0.04, rim_alpha: int = 165) -> Image.Image:
    """Render a dark minimalist rounded-square icon badge with subtle gradient & rim."""
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    pad = int(round(size * pad_ratio))
    inner_w = size - 2 * pad
    radius = max(2, int(round(inner_w * 0.235)))

    grad = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    gdraw = ImageDraw.Draw(grad)
    y0, y1 = pad, size - pad
    span = max(1, y1 - y0 - 1)
    for y in range(y0, y1):
        col = _lerp_rgb(BG_TOP, BG_BOTTOM, (y - y0) / span)
        gdraw.line([(pad, y), (size - 1 - pad, y)], fill=(*col, 255))

    # Subtle ambient cyan-emerald lift near upper center
    glow = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    gl_draw = ImageDraw.Draw(glow)
    cx = size // 2
    cy = int(size * 0.34)
    gr = max(2, int(size * 0.42))
    gl_draw.ellipse([cx - gr, cy - gr, cx + gr, cy + gr], fill=(46, 92, 88, 44))
    glow = glow.filter(ImageFilter.GaussianBlur(radius=max(1.0, size * 0.12)))
    grad = Image.alpha_composite(grad, glow)

    mask = Image.new("L", (size, size), 0)
    mdraw = ImageDraw.Draw(mask)
    mdraw.rounded_rectangle([pad, pad, size - 1 - pad, size - 1 - pad], radius=radius, fill=255)
    img.paste(grad, (0, 0), mask)

    if rim_alpha > 0:
        rim_layer = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        rdraw = ImageDraw.Draw(rim_layer)
        rim_w = max(2, int(round(size * 0.014)))
        inset = pad + rim_w // 2
        rdraw.rounded_rectangle(
            [inset, inset, size - 1 - inset, size - 1 - inset],
            radius=max(1, radius - rim_w // 2),
            outline=(RIM_COLOR[0], RIM_COLOR[1], RIM_COLOR[2], rim_alpha),
            width=rim_w,
        )
        img = Image.alpha_composite(img, rim_layer)

    return img


def _draw_gradient_arc(
    size: int,
    center: tuple[float, float],
    radius: float,
    stroke: float,
    start_deg: float,
    sweep_deg: float,
    c_start: tuple[int, int, int],
    c_mid: tuple[int, int, int],
    c_end: tuple[int, int, int],
    *,
    glow_alpha: int = 75,
) -> Image.Image:
    """Draw a smooth rounded-cap gradient circular arc with optional ambient glow."""
    layer = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    cx, cy = center
    cap_r = stroke / 2.0

    steps = max(220, int(abs(sweep_deg) * 2.5))
    for i in range(steps + 1):
        t = i / steps
        deg = start_deg + sweep_deg * t
        rad = math.radians(deg)
        x = cx + radius * math.cos(rad)
        y = cy + radius * math.sin(rad)
        if t < 0.5:
            col = _lerp_rgb(c_start, c_mid, t * 2.0)
        else:
            col = _lerp_rgb(c_mid, c_end, (t - 0.5) * 2.0)
        draw.ellipse([x - cap_r, y - cap_r, x + cap_r, y + cap_r], fill=(*col, 255))

    if glow_alpha > 0:
        glow = layer.copy()
        r, g, b, a = glow.split()
        scale = glow_alpha / 255.0
        a = a.point(lambda p: int(p * scale))
        glow = Image.merge("RGBA", (r, g, b, a)).filter(
            ImageFilter.GaussianBlur(radius=max(1.0, stroke * 0.42))
        )
        return Image.alpha_composite(glow, layer)
    return layer


def _draw_orbit_mark(
    hi: int,
    *,
    radius_ratio: float,
    stroke_ratio: float,
    orb_ratio: float,
    orb_lift_ratio: float,
    c_start: tuple[int, int, int],
    c_mid: tuple[int, int, int],
    c_end: tuple[int, int, int],
    track_rgba: tuple[int, int, int, int],
    glow_alpha: int,
    orb_glow_mult: float,
) -> Image.Image:
    """Render the Antigravity Usage orbit-ring + levitating core isotipo on transparent RGBA."""
    canvas = Image.new("RGBA", (hi, hi), (0, 0, 0, 0))
    cx = cy = hi / 2.0
    radius = hi * radius_ratio
    stroke = hi * stroke_ratio

    # Full background quota track
    track = Image.new("RGBA", (hi, hi), (0, 0, 0, 0))
    tdraw = ImageDraw.Draw(track)
    bbox = [
        cx - radius - stroke / 2.0,
        cy - radius - stroke / 2.0,
        cx + radius + stroke / 2.0,
        cy + radius + stroke / 2.0,
    ]
    tdraw.ellipse(bbox, outline=track_rgba, width=max(1, int(round(stroke))))
    canvas = Image.alpha_composite(canvas, track)

    # 270-degree green -> teal -> cyan progress arc (12 o'clock clockwise to 9 o'clock)
    arc = _draw_gradient_arc(
        hi,
        (cx, cy),
        radius,
        stroke,
        start_deg=-90.0,
        sweep_deg=270.0,
        c_start=c_start,
        c_mid=c_mid,
        c_end=c_end,
        glow_alpha=glow_alpha,
    )
    canvas = Image.alpha_composite(canvas, arc)

    # Levitating cyan-mint core orb slightly lifted above geometric center
    orb = Image.new("RGBA", (hi, hi), (0, 0, 0, 0))
    odraw = ImageDraw.Draw(orb)
    orad = hi * orb_ratio
    oy = cy - hi * orb_lift_ratio
    odraw.ellipse([cx - orad, oy - orad, cx + orad, oy + orad], fill=(*c_end, 255))
    if orb_glow_mult > 0:
        oglow = orb.filter(ImageFilter.GaussianBlur(radius=max(1.0, orad * orb_glow_mult)))
        canvas = Image.alpha_composite(canvas, oglow)
    canvas = Image.alpha_composite(canvas, orb)

    # Crisp specular mint-white core highlight
    hi_orb = Image.new("RGBA", (hi, hi), (0, 0, 0, 0))
    hdraw = ImageDraw.Draw(hi_orb)
    hr = orad * 0.58
    hdraw.ellipse(
        [cx - hr * 1.04, oy - hr * 1.12, cx + hr * 0.88, oy + hr * 0.80],
        fill=(*MINT_BRIGHT, 245),
    )
    canvas = Image.alpha_composite(canvas, hi_orb)
    return canvas


def generate_master_icon(size: int = 1024) -> Image.Image:
    """Deterministically generate the 1024x1024 master brand icon (Pure Orbit)."""
    hi = size * 2
    base = _draw_squircle_base(hi, pad_ratio=0.04, rim_alpha=165)
    mark = _draw_orbit_mark(
        hi,
        radius_ratio=0.285,
        stroke_ratio=0.125,
        orb_ratio=0.095,
        orb_lift_ratio=0.020,
        c_start=GREEN,
        c_mid=TEAL,
        c_end=CYAN,
        track_rgba=TRACK_COLOR,
        glow_alpha=78,
        orb_glow_mult=0.80,
    )
    composed = Image.alpha_composite(base, mark)
    return composed.resize((size, size), LANCZOS)


def render_tray_icon(size: int) -> Image.Image:
    """Geometrically redraw 16px and 24px ICO layers in high contrast for Windows tray/taskbar.

    Uses tighter padding, bolder stroke weight, brighter green-cyan contrast, and zero
    haze/blur bleed so the ring and core orb remain crisp at native 16x16 and 24x24 pixels.
    """
    ss = 16
    hi = size * ss
    if size <= 16:
        # Maximize usable pixels inside 16x16; no blur bleed, generous negative space around core.
        pad_ratio = 0.02
        rim_alpha = 140
        radius_ratio = 0.340
        stroke_ratio = 0.145
        orb_ratio = 0.105
        orb_lift_ratio = 0.000
        glow_alpha = 0
        orb_glow_mult = 0.0
    else:
        # 24x24: clean crisp rim + punchy geometry with minimal micro-glow.
        pad_ratio = 0.03
        rim_alpha = 175
        radius_ratio = 0.320
        stroke_ratio = 0.138
        orb_ratio = 0.102
        orb_lift_ratio = 0.012
        glow_alpha = 24
        orb_glow_mult = 0.25

    base = _draw_squircle_base(hi, pad_ratio=pad_ratio, rim_alpha=rim_alpha)
    mark = _draw_orbit_mark(
        hi,
        radius_ratio=radius_ratio,
        stroke_ratio=stroke_ratio,
        orb_ratio=orb_ratio,
        orb_lift_ratio=orb_lift_ratio,
        c_start=GREEN_HI,
        c_mid=TEAL,
        c_end=CYAN_HI,
        track_rgba=TRACK_TRAY,
        glow_alpha=glow_alpha,
        orb_glow_mult=orb_glow_mult,
    )
    composed = Image.alpha_composite(base, mark)
    return composed.resize((size, size), LANCZOS)


def render_header_isotipo(size: int) -> Image.Image:
    """Render a transparent, pixel-crisp isotipo for the widget header (14px / 28px)."""
    ss = 16
    hi = size * ss
    if size <= 14:
        radius_ratio = 0.385
        stroke_ratio = 0.165
        orb_ratio = 0.125
        orb_lift_ratio = 0.000
        glow_alpha = 0
        orb_glow_mult = 0.0
    else:
        radius_ratio = 0.375
        stroke_ratio = 0.155
        orb_ratio = 0.120
        orb_lift_ratio = 0.012
        glow_alpha = 28
        orb_glow_mult = 0.22

    mark = _draw_orbit_mark(
        hi,
        radius_ratio=radius_ratio,
        stroke_ratio=stroke_ratio,
        orb_ratio=orb_ratio,
        orb_lift_ratio=orb_lift_ratio,
        c_start=GREEN_HI if size <= 14 else GREEN,
        c_mid=TEAL,
        c_end=CYAN_HI if size <= 14 else CYAN,
        track_rgba=(74, 77, 82, 235),  # matches widget COLOR_TRACK #4A4D52
        glow_alpha=glow_alpha,
        orb_glow_mult=orb_glow_mult,
    )
    return mark.resize((size, size), LANCZOS)


def build_ico(master: Image.Image, out_ico: Path) -> dict[int, Image.Image]:
    """Build multi-layer Windows ``app.ico`` with 16, 24, 32, 48, 64, 128, 256 px layers."""
    layers: dict[int, Image.Image] = {}
    for sz in ICO_SIZES:
        if sz in (16, 24):
            layers[sz] = render_tray_icon(sz)
        else:
            layers[sz] = master.resize((sz, sz), LANCZOS)

    # Save with largest frame primary and all custom sizes provided explicitly so Pillow
    # embeds our custom 16px and 24px redraws verbatim without re-downsampling them.
    primary = layers[256]
    append = [layers[sz] for sz in ICO_SIZES if sz != 256]
    primary.save(
        out_ico,
        format="ICO",
        sizes=[(sz, sz) for sz in ICO_SIZES],
        append_images=append,
    )
    return layers


def _load_font(names: list[str], size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    font_dirs = [
        Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts",
        Path("/usr/share/fonts/truetype/dejavu"),
        Path("/System/Library/Fonts"),
    ]
    for name in names:
        for d in font_dirs:
            cand = d / name
            if cand.exists():
                try:
                    return ImageFont.truetype(str(cand), size=size)
                except OSError:
                    pass
    return ImageFont.load_default()


def _draw_mini_ring(fraction: float, size: int, color: tuple[int, int, int]) -> Image.Image:
    ss = 4
    hi = size * ss
    im = Image.new("RGBA", (hi, hi), (0, 0, 0, 0))
    draw = ImageDraw.Draw(im)
    margin = 3 * ss
    stroke = int(round(size * 0.18 * ss))
    bbox = [margin, margin, hi - 1 - margin, hi - 1 - margin]
    draw.ellipse(bbox, outline=(74, 77, 82, 255), width=stroke)
    if fraction > 0:
        start = -90.0
        end = start + 360.0 * fraction
        draw.arc(bbox, start=start, end=end, fill=(*color, 255), width=stroke)
        cx = cy = (hi - 1) / 2.0
        mid_r = ((bbox[2] - bbox[0]) - stroke) / 2.0
        cap_r = max(1.0, (stroke - 1) / 2.0)
        for deg in (start, end):
            rad = math.radians(deg)
            px = cx + mid_r * math.cos(rad)
            py = cy + mid_r * math.sin(rad)
            draw.ellipse([px - cap_r, py - cap_r, px + cap_r, py + cap_r], fill=(*color, 255))
    return im.resize((size, size), LANCZOS)


def build_social_preview(master: Image.Image, header_28: Image.Image, out_path: Path) -> Image.Image:
    """Generate a clean 1280x640 minimalist dark GitHub social preview banner."""
    w, h = 1280, 640
    img = Image.new("RGBA", (w, h), (22, 23, 26, 255))

    # Subtle vertical dark gradient background
    bg_draw = ImageDraw.Draw(img)
    for y in range(h):
        col = _lerp_rgb((28, 30, 34), (18, 19, 22), y / (h - 1))
        bg_draw.line([(0, y), (w, y)], fill=(*col, 255))

    # Subtle ambient emerald-cyan glows behind icon and preview card
    glow = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    gdraw = ImageDraw.Draw(glow)
    gdraw.ellipse([30, 80, 420, 470], fill=(94, 168, 79, 34))
    gdraw.ellipse([760, 70, 1230, 560], fill=(44, 211, 216, 28))
    glow = glow.filter(ImageFilter.GaussianBlur(radius=95))
    img = Image.alpha_composite(img, glow)

    # Very subtle dot-grid texture for technical depth
    grid = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    grdraw = ImageDraw.Draw(grid)
    for gx in range(32, w, 32):
        for gy in range(32, h, 32):
            grdraw.rectangle([gx, gy, gx + 1, gy + 1], fill=(255, 255, 255, 11))
    img = Image.alpha_composite(img, grid)

    # Outer subtle frame inset
    frame = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    fdraw = ImageDraw.Draw(frame)
    fdraw.rounded_rectangle([24, 24, w - 25, h - 25], radius=24, outline=(62, 66, 74, 120), width=1)
    img = Image.alpha_composite(img, frame)

    # Left hero column: icon mark + typography + minimal feature pills
    icon_sz = 136
    icon_im = master.resize((icon_sz, icon_sz), LANCZOS)
    shadow = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    shdraw = ImageDraw.Draw(shadow)
    shdraw.rounded_rectangle([88, 134, 88 + icon_sz, 134 + icon_sz], radius=30, fill=(0, 0, 0, 130))
    shadow = shadow.filter(ImageFilter.GaussianBlur(radius=18))
    img = Image.alpha_composite(img, shadow)
    img.alpha_composite(icon_im, (88, 124))

    draw = ImageDraw.Draw(img)
    f_title = _load_font(["segoeuib.ttf", "DejaVuSans-Bold.ttf"], 54)
    f_sub = _load_font(["segoeui.ttf", "DejaVuSans.ttf"], 24)
    f_pill = _load_font(["seguisb.ttf", "segoeui.ttf", "DejaVuSans.ttf"], 16)
    f_card_hdr = _load_font(["seguisb.ttf", "segoeuib.ttf", "DejaVuSans-Bold.ttf"], 18)
    f_card_grp = _load_font(["seguisb.ttf", "DejaVuSans-Bold.ttf"], 15)
    f_card_row = _load_font(["segoeui.ttf", "DejaVuSans.ttf"], 15)
    f_card_dim = _load_font(["segoeui.ttf", "DejaVuSans.ttf"], 13)

    draw.text((88, 292), "Antigravity Usage", font=f_title, fill=(242, 244, 247, 255))
    draw.text(
        (90, 366),
        "Minimal local quota widget for Windows.",
        font=f_sub,
        fill=(158, 165, 176, 255),
    )

    # Clean minimal feature pills
    pills = ["100% Local", "System Tray", "DPI-Aware", "Open Source"]
    px = 88
    py = 438
    for label in pills:
        bbox = draw.textbbox((0, 0), label, font=f_pill)
        tw = bbox[2] - bbox[0]
        th = bbox[3] - bbox[1]
        pw = tw + 28
        ph = 36
        draw.rounded_rectangle(
            [px, py, px + pw, py + ph],
            radius=18,
            fill=(35, 38, 44, 235),
            outline=(72, 78, 88, 180),
            width=1,
        )
        draw.text((px + pw / 2.0, py + ph / 2.0 - 1.0), label, font=f_pill, fill=(208, 214, 224, 255), anchor="mm")
        px += pw + 12

    # Right column: stylized dark widget preview card (illustrative mock)
    cx0, cy0, cx1, cy1 = 804, 128, 1188, 512
    card_shadow = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    csdraw = ImageDraw.Draw(card_shadow)
    csdraw.rounded_rectangle([cx0, cy0 + 14, cx1, cy1 + 14], radius=18, fill=(0, 0, 0, 165))
    card_shadow = card_shadow.filter(ImageFilter.GaussianBlur(radius=24))
    img = Image.alpha_composite(img, card_shadow)

    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle(
        [cx0, cy0, cx1, cy1],
        radius=16,
        fill=(*BG_DARK, 255),
        outline=(68, 72, 80, 220),
        width=1,
    )

    # Card header bar
    hdr_icon = header_28.resize((20, 20), LANCZOS)
    img.alpha_composite(hdr_icon, (cx0 + 22, cy0 + 20))
    draw = ImageDraw.Draw(img)
    draw.text((cx0 + 50, cy0 + 18), "Usage", font=f_card_hdr, fill=(238, 240, 243, 255))

    # Subtle header controls (refresh / min / close glyphs drawn geometrically)
    ctrl_y = cy0 + 30
    # Close X
    x_cx = cx1 - 28
    draw.line([(x_cx - 5, ctrl_y - 5), (x_cx + 5, ctrl_y + 5)], fill=(140, 146, 156, 255), width=2)
    draw.line([(x_cx + 5, ctrl_y - 5), (x_cx - 5, ctrl_y + 5)], fill=(140, 146, 156, 255), width=2)
    # Minimize -
    m_cx = cx1 - 58
    draw.line([(m_cx - 5, ctrl_y), (m_cx + 5, ctrl_y)], fill=(140, 146, 156, 255), width=2)
    # Refresh arc
    r_cx = cx1 - 88
    draw.arc([r_cx - 6, ctrl_y - 6, r_cx + 6, ctrl_y + 6], start=35, end=315, fill=(140, 146, 156, 255), width=2)

    # Divider
    draw.line([(cx0 + 20, cy0 + 56), (cx1 - 20, cy0 + 56)], fill=(48, 51, 58, 255), width=1)

    # Illustrative quota groups
    groups = [
        (
            "Gemini Models",
            [
                ("Weekly limit", "Resets in 5d 4h", "76% left", 0.76, GREEN),
                ("5h limit", "Resets in 3h 20m", "92% left", 0.92, GREEN),
            ],
        ),
        (
            "Claude & GPT Models",
            [
                ("Weekly limit", "Resets in 4d 11h", "54% left", 0.54, GREEN),
                ("5h limit", "Resets in 1h 45m", "22% left", 0.22, AMBER),
            ],
        ),
    ]

    ry = cy0 + 74
    for g_idx, (gname, rows) in enumerate(groups):
        if g_idx > 0:
            draw.line([(cx0 + 22, ry - 8), (cx1 - 22, ry - 8)], fill=(46, 49, 56, 255), width=1)
            ry += 10
        draw.text((cx0 + 24, ry), gname, font=f_card_grp, fill=(214, 219, 226, 255))
        ry += 28
        for title, reset_txt, pct_txt, frac, col in rows:
            ring = _draw_mini_ring(frac, 26, col)
            img.alpha_composite(ring, (cx0 + 24, ry + 4))
            draw = ImageDraw.Draw(img)
            draw.text((cx0 + 62, ry + 1), title, font=f_card_row, fill=(228, 232, 238, 255))
            draw.text((cx0 + 62, ry + 20), reset_txt, font=f_card_dim, fill=(134, 141, 152, 255))
            pb = draw.textbbox((0, 0), pct_txt, font=f_card_row)
            pw = pb[2] - pb[0]
            draw.text((cx1 - 24 - pw, ry + 8), pct_txt, font=f_card_row, fill=(210, 216, 224, 255))
            ry += 54

    out_rgb = img.convert("RGB")
    out_rgb.save(out_path, format="PNG", optimize=True)
    return out_rgb


def verify_outputs(assets_dir: Path) -> None:
    """Verify dimensions, modes, and ICO layer table of generated assets."""
    master_p = assets_dir / "icon_1024.png"
    ico_p = assets_dir / "app.ico"
    h14_p = assets_dir / "header_icon_14.png"
    h28_p = assets_dir / "header_icon_28.png"
    social_p = assets_dir / "social-preview.png"

    with Image.open(master_p) as im:
        assert im.size == (1024, 1024), f"Expected 1024x1024, got {im.size}"
        assert im.mode == "RGBA", f"Expected RGBA, got {im.mode}"

    with Image.open(h14_p) as im:
        assert im.size == (14, 14) and im.mode == "RGBA", f"Invalid header_icon_14: {im.size} {im.mode}"

    with Image.open(h28_p) as im:
        assert im.size == (28, 28) and im.mode == "RGBA", f"Invalid header_icon_28: {im.size} {im.mode}"

    with Image.open(social_p) as im:
        assert im.size == (1280, 640), f"Invalid social-preview: {im.size}"

    with Image.open(ico_p) as im:
        ico_sizes = sorted(im.info.get("sizes", set()))
        expected = [(s, s) for s in ICO_SIZES]
        assert ico_sizes == expected, f"Expected ICO sizes {expected}, got {ico_sizes}"
        # Verify every embedded frame can be loaded
        for sz in expected:
            frame = im.ico.getimage(sz)
            assert frame.size == sz, f"ICO frame mismatch for {sz}: {frame.size}"


def main() -> None:
    repo_root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description="Generate Antigravity Usage icons and brand assets.")
    parser.add_argument("--assets-dir", type=Path, default=repo_root / "assets")
    parser.add_argument(
        "--regenerate-master",
        action="store_true",
        help="Regenerate assets/icon_1024.png even if it already exists.",
    )
    args = parser.parse_args()

    assets_dir: Path = args.assets_dir
    assets_dir.mkdir(parents=True, exist_ok=True)
    master_path = assets_dir / "icon_1024.png"

    if args.regenerate_master or not master_path.exists():
        master = generate_master_icon(1024)
        master.save(master_path, format="PNG", optimize=True)
        print(f"Generated master: {master_path} ({master.size})")
    else:
        with Image.open(master_path) as raw:
            master = raw.convert("RGBA")
        if master.size != (1024, 1024):
            master = master.resize((1024, 1024), LANCZOS)
        print(f"Loaded master: {master_path} ({master.size})")

    ico_path = assets_dir / "app.ico"
    build_ico(master, ico_path)
    print(f"Generated ICO: {ico_path} layers={list(ICO_SIZES)}")

    h14 = render_header_isotipo(14)
    h14_path = assets_dir / "header_icon_14.png"
    h14.save(h14_path, format="PNG", optimize=True)
    print(f"Generated header icon: {h14_path} ({h14.size})")

    h28 = render_header_isotipo(28)
    h28_path = assets_dir / "header_icon_28.png"
    h28.save(h28_path, format="PNG", optimize=True)
    print(f"Generated header icon: {h28_path} ({h28.size})")

    social_path = assets_dir / "social-preview.png"
    build_social_preview(master, h28, social_path)
    print(f"Generated social preview: {social_path} (1280x640)")

    verify_outputs(assets_dir)
    print("Verification PASSED for all assets and ICO layers.")


if __name__ == "__main__":
    main()
