"""Clean aspect-locked cover rasterizers on a transparent terminal background."""

from __future__ import annotations

import io
import math
import urllib.request
from functools import lru_cache
from typing import Optional

import numpy as np
from PIL import Image, ImageEnhance, ImageOps
from rich.segment import Segment
from rich.style import Style
from textual.strip import Strip

SPINNER = "|/-\\"

# Pure geometric density ramps (NO letters/brackets so covers never look like text!).
RAMP_ASCII = "  .,:-=+*#%@"
RAMP_BLOCKS = " ░▒▓█"
ART_MODES = ("ascii", "blocks", "braille", "hd")

_BRAILLE_BITS = (
    (0x01, 0x08),
    (0x02, 0x10),
    (0x04, 0x20),
    (0x40, 0x80),
)
_BAYER_4X2 = (
    np.array([[0.0, 4.0], [6.0, 2.0], [1.0, 5.0], [7.0, 3.0]], dtype=np.float32) / 7.0 - 0.5
) * 0.24

_UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) tfvims"}


@lru_cache(maxsize=8192)
def _fg_style(r: int, g: int, b: int, bold: bool = False) -> Style:
    return Style(color=f"#{r:02x}{g:02x}{b:02x}", bold=bold)


@lru_cache(maxsize=8192)
def _fb_style(fr: int, fg: int, fb: int, br: int, bg: int, bb: int) -> Style:
    return Style(color=f"#{fr:02x}{fg:02x}{fb:02x}", bgcolor=f"#{br:02x}{bg:02x}{bb:02x}")


@lru_cache(maxsize=512)
def hex_rgb(h: str) -> tuple[int, int, int]:
    h = h.lstrip("#")
    if len(h) != 6:
        return (190, 195, 255)
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))


def fetch_image(url: str, timeout: float = 8.0) -> Optional[Image.Image]:
    """Download thumbnail, trim letterbox/pillarbox black borders, square-crop."""
    try:
        req = urllib.request.Request(url, headers=_UA)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = resp.read()
        img = Image.open(io.BytesIO(data)).convert("RGB")
    except Exception:  # noqa: BLE001
        return None

    # Trim dark letterbox AND pillarbox borders (e.g. 16:9 YouTube frame around 1:1 cover)
    arr = np.asarray(img, dtype=np.float32)
    row_lum = arr.mean(axis=(1, 2))
    bright_y = np.where(row_lum > 14.0)[0]
    if len(bright_y) >= img.height * 0.45:
        img = img.crop((0, int(bright_y[0]), img.width, int(bright_y[-1]) + 1))

    arr = np.asarray(img, dtype=np.float32)
    col_lum = arr.mean(axis=(0, 2))
    bright_x = np.where(col_lum > 14.0)[0]
    if len(bright_x) >= img.width * 0.45:
        img = img.crop((int(bright_x[0]), 0, int(bright_x[-1]) + 1, img.height))

    side = min(img.width, img.height)
    x0 = (img.width - side) // 2
    y0 = (img.height - side) // 2
    img = img.crop((x0, y0, x0 + side, y0 + side))
    img = ImageOps.autocontrast(img, cutoff=1)
    img = ImageEnhance.Color(img).enhance(1.30)
    img = ImageEnhance.Sharpness(img).enhance(1.25)
    return img


def fit_square_cells(box_w: int, box_h: int) -> tuple[int, int, int, int]:
    """Return `(art_w, art_h, pad_x, pad_y)` for a true 1:1 square (2:1 cells)."""
    if box_w <= 2 or box_h <= 1:
        return max(1, box_w), max(1, box_h), 0, 0
    art_h = min(box_h, max(2, box_w // 2))
    art_w = min(box_w, art_h * 2)
    pad_x = (box_w - art_w) // 2
    pad_y = (box_h - art_h) // 2
    return art_w, art_h, pad_x, pad_y


def render_cover_strips(
    img: Image.Image,
    box_w: int,
    box_h: int,
    art_mode: str = "ascii",
) -> list[Strip]:
    """Render cover into `box_h` transparent `Strip` lines, centered at 1:1 aspect."""
    art_w, art_h, pad_x, pad_y = fit_square_cells(box_w, box_h)
    pad_right = max(0, box_w - art_w - pad_x)

    if art_mode == "hd":
        inner = _strips_halfblock(img, art_w, art_h)
    elif art_mode == "braille":
        inner = _strips_braille(img, art_w, art_h)
    elif art_mode == "blocks":
        inner = _strips_ramp(img, art_w, art_h, RAMP_BLOCKS)
    else:
        inner = _strips_ramp(img, art_w, art_h, RAMP_ASCII)

    blank = Strip([Segment(" " * box_w)])
    out: list[Strip] = [blank] * pad_y
    left_seg = [Segment(" " * pad_x)] if pad_x else []
    right_seg = [Segment(" " * pad_right)] if pad_right else []
    for st in inner:
        out.append(Strip([*left_seg, *st._segments, *right_seg]))
    while len(out) < box_h:
        out.append(blank)
    return out[:box_h]


def _boost_visible_rgb(rgb: np.ndarray, norm: np.ndarray) -> np.ndarray:
    """Ensure visible glyphs never have near-black invisible foreground RGB."""
    peak = np.maximum(rgb.max(axis=2, keepdims=True), 1.0)
    min_peak = 75.0 + norm[:, :, None] * 180.0
    scale = np.maximum(1.0, min_peak / peak)
    return np.clip(rgb * scale, 0, 255)


def _strips_ramp(img: Image.Image, cols: int, rows: int, ramp: str) -> list[Strip]:
    scaled = img.resize((cols, rows), Image.Resampling.LANCZOS)
    rgb = np.asarray(scaled, dtype=np.float32)
    lum = (rgb[:, :, 0] * 0.2126 + rgb[:, :, 1] * 0.7152 + rgb[:, :, 2] * 0.0722) / 255.0
    lo, hi = float(np.percentile(lum, 2)), float(np.percentile(lum, 98))
    norm = np.clip((lum - lo) / max(hi - lo, 0.08), 0.0, 1.0)

    fg = (_boost_visible_rgb(rgb, norm).astype(np.uint8) & 0xFC).tolist()
    last = len(ramp) - 1
    idxs = np.round(norm * last).astype(np.int32).tolist()

    strips: list[Strip] = []
    for y in range(rows):
        segs: list[Segment] = []
        r_idx = idxs[y]
        r_fg = fg[y]
        for x in range(cols):
            ch = ramp[r_idx[x]]
            if ch == " ":
                segs.append(Segment(" "))
            else:
                r, g, b = r_fg[x]
                segs.append(Segment(ch, _fg_style(r, g, b, r_idx[x] >= last - 1)))
        strips.append(Strip(segs).simplify())
    return strips


def _strips_braille(img: Image.Image, cols: int, rows: int) -> list[Strip]:
    sub = img.resize((cols * 2, rows * 4), Image.Resampling.BILINEAR)
    rgb = np.asarray(sub, dtype=np.float32)
    lum = (rgb[:, :, 0] * 0.2126 + rgb[:, :, 1] * 0.7152 + rgb[:, :, 2] * 0.0722) / 255.0
    lo, hi = float(np.percentile(lum, 3)), float(np.percentile(lum, 98))
    norm = np.clip((lum - lo) / max(hi - lo, 0.08), 0.0, 1.0)

    blocks = norm.reshape(rows, 4, cols, 2)
    on = (blocks + _BAYER_4X2[None, :, None, :]) > 0.26
    code = np.full((rows, cols), 0x2800, dtype=np.int32)
    for dy in range(4):
        for dx in range(2):
            code += on[:, dy, :, dx].astype(np.int32) * _BRAILLE_BITS[dy][dx]

    rgb_blocks = rgb.reshape(rows, 4, cols, 2, 3)
    weights = np.maximum(blocks, 0.1)[:, :, :, :, None]
    cell_rgb = (rgb_blocks * weights).sum(axis=(1, 3)) / weights.sum(axis=(1, 3))
    cell_lum = blocks.mean(axis=(1, 3))
    fg = (_boost_visible_rgb(cell_rgb, cell_lum).astype(np.uint8) & 0xFC).tolist()
    codes = code.tolist()

    strips: list[Strip] = []
    for y in range(rows):
        segs: list[Segment] = []
        r_c = codes[y]
        r_fg = fg[y]
        for x in range(cols):
            c = r_c[x]
            if c == 0x2800:
                segs.append(Segment(" "))
            else:
                r, g, b = r_fg[x]
                segs.append(Segment(chr(c), _fg_style(r, g, b)))
        strips.append(Strip(segs).simplify())
    return strips


def _strips_halfblock(img: Image.Image, cols: int, rows: int) -> list[Strip]:
    sub = img.resize((cols, rows * 2), Image.Resampling.LANCZOS)
    rgb = np.asarray(sub, dtype=np.float32)
    lum = rgb[:, :, 0] * 0.299 + rgb[:, :, 1] * 0.587 + rgb[:, :, 2] * 0.114
    q = (np.clip(rgb, 0, 255).astype(np.uint8) & 0xFC).tolist()
    dark = (lum < 14.0).tolist()

    strips: list[Strip] = []
    for y in range(rows):
        rt, rb = q[y * 2], q[y * 2 + 1]
        dt, db = dark[y * 2], dark[y * 2 + 1]
        segs: list[Segment] = []
        for x in range(cols):
            if dt[x] and db[x]:
                # Keep pitch-black background pixels transparent so glass blur shows
                segs.append(Segment(" "))
            elif db[x]:
                fr, fg_c, fb = rt[x]
                segs.append(Segment("▀", _fg_style(fr, fg_c, fb)))
            elif dt[x]:
                br, bg_c, bb = rb[x]
                segs.append(Segment("▄", _fg_style(br, bg_c, bb)))
            else:
                fr, fg_c, fb = rt[x]
                br, bg_c, bb = rb[x]
                segs.append(Segment("▀", _fb_style(fr, fg_c, fb, br, bg_c, bb)))
        strips.append(Strip(segs).simplify())
    return strips


def render_vinyl_strips(
    box_w: int,
    box_h: int,
    angle: float,
    primary: str,
    secondary: str,
    accent: str,
) -> list[Strip]:
    """Aspect-locked 1:1 spinning ASCII vinyl on a transparent background."""
    art_w, art_h, pad_x, pad_y = fit_square_cells(box_w, box_h)
    pad_right = max(0, box_w - art_w - pad_x)
    c_pri = hex_rgb(primary)
    c_sec = hex_rgb(secondary)
    c_acc = hex_rgb(accent)

    cx = (art_w - 1) / 2.0
    cy = (art_h - 1) / 2.0
    rx = max(3.0, cx)
    ry = max(1.5, cy)

    blank = Strip([Segment(" " * box_w)])
    out: list[Strip] = [blank] * pad_y
    left_seg = [Segment(" " * pad_x)] if pad_x else []
    right_seg = [Segment(" " * pad_right)] if pad_right else []

    for y in range(art_h):
        dy = (y - cy) / ry
        segs: list[Segment] = list(left_seg)
        for x in range(art_w):
            dx = (x - cx) / rx
            d = math.hypot(dx, dy)
            if d > 1.02:
                segs.append(Segment(" "))
                continue
            theta = math.atan2(dy, dx)
            sheen = 0.5 + 0.5 * math.cos(2.0 * (theta - angle))
            if d > 0.90:
                ch = "@" if sheen > 0.6 else "#"
                segs.append(Segment(ch, _fg_style(*c_pri, True)))
            elif d < 0.14:
                segs.append(Segment("o", _fg_style(*c_acc, True)))
            elif d < 0.36:
                ch = "#" if d > 0.26 else "*"
                segs.append(Segment(ch, _fg_style(*c_acc, True)))
            else:
                val = 0.25 + 0.55 * (sheen ** 2.0) + 0.15 * math.sin(d * 20.0)
                ch = " .:-=+*#"[min(7, max(1, int(val * 8)))]
                r = int(c_sec[0] * (1 - sheen * 0.4) + c_acc[0] * (sheen * 0.4)) & 0xFC
                g = int(c_sec[1] * (1 - sheen * 0.4) + c_acc[1] * (sheen * 0.4)) & 0xFC
                b = int(c_sec[2] * (1 - sheen * 0.4) + c_acc[2] * (sheen * 0.4)) & 0xFC
                segs.append(Segment(ch, _fg_style(r, g, b)))
        segs.extend(right_seg)
        out.append(Strip(segs).simplify())

    while len(out) < box_h:
        out.append(blank)
    return out[:box_h]


def bar(frac: float, width: int, fill: str = "=", head: str = ">", empty: str = "-") -> tuple[str, str, str]:
    width = max(0, width)
    frac = min(max(frac, 0.0), 1.0)
    filled = int(frac * width)
    if filled >= width:
        return fill * width, "", ""
    return fill * filled, head, empty * (width - filled - 1)


def resample(values: list[float], n: int) -> list[float]:
    if n <= 0:
        return []
    if not values:
        return [0.0] * n
    m = len(values)
    if m == n:
        return list(values)
    out = []
    for i in range(n):
        pos = i * (m - 1) / max(n - 1, 1)
        a = int(pos)
        b = min(a + 1, m - 1)
        t = pos - a
        out.append(values[a] * (1 - t) + values[b] * t)
    return out
