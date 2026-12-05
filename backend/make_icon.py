# -*- coding: utf-8 -*-
"""Regenerate the TestCopilot app-icon set (no browser, no brand-file dependency).

The mark is two round-capped strokes — an instrument-blue bracket and an amber
check — so it can be drawn exactly with Pillow instead of rasterising an SVG.
That keeps the committed ``assets/`` artefacts reproducible from a clean clone
(``docs/brand/`` is a local design folder and is git-ignored).

Geometry and palette come from ``docs/brand/testcopilot-mark.svg``
(viewBox 0 0 48 48, stroke-width 6).

Usage::

    python make_icon.py        # rewrites assets/app.ico + favicon-*.png
                               # and the tracked frontend/public copies
"""
from pathlib import Path

from PIL import Image, ImageDraw

HERE = Path(__file__).resolve().parent
ASSETS = HERE / "assets"
PUBLIC = HERE.parent / "frontend" / "public"

# Brand palette (docs/brand/testcopilot-brand-preview.html)
BLUE = (0x22, 0x96, 0xC4, 255)
AMBER = (0xE8, 0xA3, 0x3D, 255)
PLATE = (0x15, 0x1A, 0x1F, 255)

STROKE = 6.0          # SVG stroke-width, in viewBox units
VB = 48.0             # viewBox edge
SUPERSAMPLE = 8       # draw at 8x then downsample for smooth edges
RADIUS_RATIO = 0.22   # plate corner radius / icon edge
MARK_RATIO = 0.86     # mark width / icon width (breathing room on the plate)
SIZES = [16, 20, 24, 32, 40, 48, 64, 128, 256]


def _scale(size: int):
    """Return (factor, offset) mapping viewBox units onto a *size* canvas."""
    f = size * MARK_RATIO / VB
    off = (size - VB * f) / 2
    return f, off


def _p(x: float, y: float, f: float, off: float):
    return (off + x * f, off + y * f)


def _cap(d: ImageDraw.ImageDraw, xy, r: float, color) -> None:
    """Round line cap: a filled circle at an endpoint."""
    cx, cy = xy
    d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=color)


def _arc_points(cx: float, cy: float, r: float,
                a0: float, a1: float, steps: int = 12):
    """Sample a circular arc (degrees, clockwise, 0° = +x, y grows downward)."""
    import math

    return [(cx + r * math.cos(math.radians(a0 + (a1 - a0) * i / steps)),
             cy + r * math.sin(math.radians(a0 + (a1 - a0) * i / steps)))
            for i in range(steps + 1)]


def draw_mark(size: int) -> Image.Image:
    """The bracket + check on transparency, at *size* px."""
    s = size * SUPERSAMPLE
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    f, off = _scale(s)
    w = STROKE * f
    r = w / 2

    # ---- bracket: M33 8 H16 A8 8 0 0 0 8 16 V32 A8 8 0 0 0 16 40 H33 ----
    # One polyline through sampled corner arcs + joint="curve": independent
    # line/arc primitives leave wedge-shaped notches at the corners because
    # their strokes are butt-capped.
    pts = [ _p(33, 8, f, off), _p(16, 8, f, off) ]
    pts += [_p(x, y, f, off) for x, y in _arc_points(16, 16, 8, 270, 180)]
    pts += [_p(8, 32, f, off)]
    pts += [_p(x, y, f, off) for x, y in _arc_points(16, 32, 8, 180, 90)]
    pts += [_p(16, 40, f, off), _p(33, 40, f, off)]
    d.line(pts, fill=BLUE, width=int(round(w)), joint="curve")
    _cap(d, _p(33, 8, f, off), r, BLUE)
    _cap(d, _p(33, 40, f, off), r, BLUE)

    # ---- check: M19.5 24.5 l7 7 L40.5 14 ----
    d.line([_p(19.5, 24.5, f, off), _p(26.5, 31.5, f, off), _p(40.5, 14, f, off)],
           fill=AMBER, width=int(round(w)), joint="curve")
    _cap(d, _p(19.5, 24.5, f, off), r, AMBER)
    _cap(d, _p(40.5, 14, f, off), r, AMBER)

    return img.resize((size, size), Image.LANCZOS)


def on_plate(size: int) -> Image.Image:
    """Mark on the graphite rounded plate used for the OS-level app icon."""
    canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(canvas)
    d.rounded_rectangle([0, 0, size - 1, size - 1],
                        radius=int(size * RADIUS_RATIO), fill=PLATE)
    canvas.alpha_composite(draw_mark(size))
    return canvas


def main() -> int:
    ASSETS.mkdir(parents=True, exist_ok=True)
    master = on_plate(1024)
    master.save(ASSETS / "app.ico", format="ICO",
                sizes=[(s, s) for s in SIZES])
    master.save(ASSETS / "app-512.png")
    for s, name in ((32, "favicon-32.png"), (64, "favicon-64.png"),
                    (180, "favicon-180.png")):
        master.resize((s, s), Image.LANCZOS).save(ASSETS / name)

    # Tracked sources of /logo-*.png and /apple-touch-icon.png: vite copies
    # public/ into the build, so they must match the exe icon.
    for src, dst in (("favicon-32.png", "logo-32.png"),
                     ("favicon-64.png", "logo-64.png"),
                     ("favicon-180.png", "logo-180.png"),
                     ("favicon-180.png", "apple-touch-icon.png")):
        (PUBLIC / dst).write_bytes((ASSETS / src).read_bytes())

    print("app.ico sizes:", SIZES)
    print("assets:", sorted(p.name for p in ASSETS.iterdir()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
