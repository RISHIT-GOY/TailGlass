"""Generate a crisp anti-aliased liquid-glass icon (tailglass.ico + tailglass-logo.png)."""

from __future__ import annotations

import math
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

OUT_PATH = Path(__file__).resolve().parent / "tailglass.ico"
LOGO_PNG_PATH = Path(__file__).resolve().parent / "tailglass-logo.png"
SIZE = 1024  # Render at 2x/4x for ultra-smooth anti-aliased curves


def _cubic_bezier(p0, p1, p2, p3, steps=48):
    pts = []
    for i in range(steps + 1):
        t = i / steps
        mt = 1 - t
        x = mt**3 * p0[0] + 3 * mt**2 * t * p1[0] + 3 * mt * t**2 * p2[0] + t**3 * p3[0]
        y = mt**3 * p0[1] + 3 * mt**2 * t * p1[1] + 3 * mt * t**2 * p2[1] + t**3 * p3[1]
        pts.append((x, y))
    return pts


def _make_primary_leaf() -> list[tuple[float, float]]:
    # Smooth teardrop/leaf matching ui/index.html SVG brand mark (viewBox 0..28 scaled to 1024)
    s = SIZE / 28.0
    p0 = (5.4 * s, 18.7 * s)
    c1 = _cubic_bezier(p0, (5.4 * s, 12.1 * s), (10.5 * s, 6.4 * s), (17.5 * s, 5.0 * s))
    c2 = _cubic_bezier((17.5 * s, 5.0 * s), (19.4 * s, 9.6 * s), (18.3 * s, 14.5 * s), (14.7 * s, 18.1 * s))
    c3 = _cubic_bezier((14.7 * s, 18.1 * s), (11.8 * s, 21.0 * s), (8.4 * s, 22.0 * s), p0)
    return c1 + c2[1:] + c3[1:]


def _make_secondary_wave() -> list[tuple[float, float]]:
    s = SIZE / 28.0
    p0 = (12.4 * s, 22.8 * s)
    c1 = _cubic_bezier(p0, (16.9 * s, 23.6 * s), (21.6 * s, 21.0 * s), (23.0 * s, 16.3 * s))
    c2 = _cubic_bezier((23.0 * s, 16.3 * s), (20.4 * s, 15.9 * s), (17.8 * s, 16.6 * s), (15.7 * s, 18.4 * s))
    c3 = _cubic_bezier((15.7 * s, 18.4 * s), (13.9 * s, 19.9 * s), (12.8 * s, 21.3 * s), p0)
    return c1 + c2[1:] + c3[1:]


def _make_base() -> Image.Image:
    img = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))

    # Rounded dark obsidian-glass squircle mask
    mask = Image.new("L", (SIZE, SIZE), 0)
    pad = 56
    ImageDraw.Draw(mask).rounded_rectangle([pad, pad, SIZE - pad, SIZE - pad], radius=232, fill=255)

    # Smooth diagonal liquid-mesh backdrop (computed at 256 then upscaled cleanly)
    low = 256
    bg_low = Image.new("RGBA", (low, low), (6, 10, 22, 255))
    px = bg_low.load()
    for y in range(low):
        for x in range(low):
            nx = x / (low - 1)
            ny = y / (low - 1)
            d1 = math.hypot(nx - 0.25, ny - 0.22)
            d2 = math.hypot(nx - 0.79, ny - 0.76)
            d3 = math.hypot(nx - 0.75, ny - 0.22)
            g1 = max(0.0, 1.0 - d1 * 1.38) ** 2.1
            g2 = max(0.0, 1.0 - d2 * 1.42) ** 2.0
            g3 = max(0.0, 1.0 - d3 * 1.5) ** 2.1
            r = int(min(255, 7 + 52 * g1 + 124 * g3 + 18 * g2))
            g = int(min(255, 11 + 172 * g1 + 88 * g3 + 182 * g2))
            b = int(min(255, 25 + 240 * g1 + 236 * g3 + 168 * g2))
            px[x, y] = (r, g, b, 255)

    bg = bg_low.resize((SIZE, SIZE), Image.Resampling.BICUBIC)
    bg.putalpha(mask)
    img = Image.alpha_composite(img, bg)

    # Soft upper dome sheen
    sheen = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
    ImageDraw.Draw(sheen).ellipse([90, -140, SIZE - 90, 440], fill=(255, 255, 255, 52))
    sheen = sheen.filter(ImageFilter.GaussianBlur(30))
    sheen_masked = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
    sheen_masked.paste(sheen, (0, 0), mask)
    img = Image.alpha_composite(img, sheen_masked)

    # Subtle crisp outer glass bevel
    rim = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
    ImageDraw.Draw(rim).rounded_rectangle(
        [pad + 6, pad + 6, SIZE - pad - 6, SIZE - pad - 6],
        radius=226,
        outline=(255, 255, 255, 150),
        width=12,
    )
    img = Image.alpha_composite(img, rim)

    leaf_pts = _make_primary_leaf()
    wave_pts = _make_secondary_wave()

    # Soft drop shadow under both fluid shards
    shadow = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
    sd = ImageDraw.Draw(shadow)
    sd.polygon([(x, y + 26) for x, y in leaf_pts], fill=(0, 0, 0, 125))
    sd.polygon([(x, y + 22) for x, y in wave_pts], fill=(0, 0, 0, 110))
    shadow = shadow.filter(ImageFilter.GaussianBlur(36))
    img = Image.alpha_composite(img, shadow)

    # Primary glass leaf with smooth white -> sky -> indigo gradient
    leaf_mask = Image.new("L", (SIZE, SIZE), 0)
    ImageDraw.Draw(leaf_mask).polygon(leaf_pts, fill=242)
    lg_low = Image.new("RGBA", (low, low), (255, 255, 255, 255))
    lpx = lg_low.load()
    for y in range(low):
        for x in range(low):
            t = max(0.0, min(1.0, (x / low * 0.55 + y / low * 0.45 - 0.2) * 1.6))
            r = int(252 * (1 - t) + 125 * t)
            g = int(254 * (1 - t) + 158 * t)
            b = 255
            lpx[x, y] = (r, g, b, 255)
    leaf_grad = lg_low.resize((SIZE, SIZE), Image.Resampling.BICUBIC)
    leaf_grad.putalpha(leaf_mask)
    img = Image.alpha_composite(img, leaf_grad)

    # Secondary fluid ribbon with smooth mint -> cyan gradient
    wave_mask = Image.new("L", (SIZE, SIZE), 0)
    ImageDraw.Draw(wave_mask).polygon(wave_pts, fill=236)
    wg_low = Image.new("RGBA", (low, low), (94, 234, 212, 255))
    wpx = wg_low.load()
    for y in range(low):
        for x in range(low):
            t = max(0.0, min(1.0, (x / low - 0.42) * 2.2))
            r = int(94 * (1 - t) + 56 * t)
            g = int(234 * (1 - t) + 189 * t)
            b = int(212 * (1 - t) + 248 * t)
            wpx[x, y] = (r, g, b, 255)
    wave_grad = wg_low.resize((SIZE, SIZE), Image.Resampling.BICUBIC)
    wave_grad.putalpha(wave_mask)
    img = Image.alpha_composite(img, wave_grad)

    # Glossy inner edge highlight along upper-left curve of primary leaf
    hl_pts = _cubic_bezier(
        (5.9 * SIZE / 28, 17.6 * SIZE / 28),
        (6.0 * SIZE / 28, 12.2 * SIZE / 28),
        (10.5 * SIZE / 28, 7.1 * SIZE / 28),
        (16.7 * SIZE / 28, 5.7 * SIZE / 28),
        steps=48,
    )
    hl = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
    ImageDraw.Draw(hl).line(hl_pts, fill=(255, 255, 255, 215), width=14, joint="curve")
    hl = hl.filter(ImageFilter.GaussianBlur(3))
    img = Image.alpha_composite(img, hl)

    return img


def main() -> None:
    base = _make_base()
    sizes = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]
    base.save(OUT_PATH, format="ICO", sizes=sizes)
    base.resize((256, 256), Image.Resampling.LANCZOS).save(LOGO_PNG_PATH, format="PNG")
    print(f"Generated {OUT_PATH} ({OUT_PATH.stat().st_size} bytes)")
    print(f"Generated {LOGO_PNG_PATH} ({LOGO_PNG_PATH.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
