"""Pure-Python + Pillow Kitty Graphics micro-ASCII renderer and overlay controller."""

from __future__ import annotations

import base64
import fcntl
import functools
import io
import os
import shutil
import struct
import subprocess
import termios
from typing import Optional

from PIL import Image, ImageDraw, ImageFont

_ASCII_RAMP = " .,:;irsXA253hMHGS#9B&@"
_BLOCK_RAMP = " ░▒▓█"
_BRAILLE_BITS = (
    (0, 0, 0x01),
    (0, 1, 0x02),
    (0, 2, 0x04),
    (1, 0, 0x08),
    (1, 1, 0x10),
    (1, 2, 0x20),
    (0, 3, 0x40),
    (1, 3, 0x80),
)

_FONT_CANDIDATES = (
    "/usr/share/fonts/noto/NotoSansMono-Regular.ttf",
    "/usr/share/fonts/TTF/JetBrainsMonoNLNerdFontMono-Regular.ttf",
    "/usr/share/fonts/TTF/JetBrainsMonoNLNerdFont-Regular.ttf",
    "/usr/share/fonts/TTF/DejaVuSansMono.ttf",
    "/usr/share/fonts/dejavu/DejaVuSansMono.ttf",
)

_CACHED_FONT_PATH: Optional[str] = None
_FONT_PATH_CHECKED = False


def query_cell_size(tty_path: str = "/dev/tty") -> tuple[int, int]:
    """Query terminal cell pixel dimensions ``(width_px, height_px)`` via TIOCGWINSZ."""
    try:
        fd = os.open(tty_path, os.O_RDONLY | os.O_NOCTTY)
        try:
            buf = fcntl.ioctl(fd, termios.TIOCGWINSZ, b"\x00" * 8)
        finally:
            os.close(fd)
        rows, cols, xpx, ypx = struct.unpack("HHHH", buf)
        if rows > 0 and cols > 0 and xpx > 0 and ypx > 0:
            return max(4, xpx // cols), max(8, ypx // rows)
    except OSError:
        pass
    return 9, 18


def _resolve_mono_font_path() -> Optional[str]:
    global _CACHED_FONT_PATH, _FONT_PATH_CHECKED
    if _FONT_PATH_CHECKED:
        return _CACHED_FONT_PATH
    _FONT_PATH_CHECKED = True

    for cand in _FONT_CANDIDATES:
        if os.path.isfile(cand):
            _CACHED_FONT_PATH = cand
            return _CACHED_FONT_PATH

    if shutil.which("fc-match"):
        try:
            res = subprocess.run(
                ["fc-match", "-f", "%{file}", "monospace"],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                timeout=0.5,
                check=False,
            )
            path = res.stdout.strip()
            if path and os.path.isfile(path):
                _CACHED_FONT_PATH = path
                return _CACHED_FONT_PATH
        except (OSError, subprocess.SubprocessError):
            pass
    return None


@functools.lru_cache(maxsize=12)
def _find_mono_font(size_px: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    path = _resolve_mono_font_path()
    if path:
        try:
            return ImageFont.truetype(path, max(6, int(size_px)))
        except OSError:
            pass
    return ImageFont.load_default()


def _center_square(img: Image.Image) -> Image.Image:
    rgba = img.convert("RGBA")
    w, h = rgba.size
    if w != h:
        side = min(w, h)
        left = (w - side) // 2
        top = (h - side) // 2
        rgba = rgba.crop((left, top, left + side, top + side))
    return rgba


def _lift_rgb(r: int, g: int, b: int) -> tuple[int, int, int]:
    return (
        min(255, int(r * 1.12) + 14),
        min(255, int(g * 1.12) + 14),
        min(255, int(b * 1.12) + 14),
    )


def _encode_png(canvas: Image.Image) -> bytes:
    buf = io.BytesIO()
    canvas.save(buf, format="PNG", compress_level=1)
    return buf.getvalue()


def render_micro_ascii_png(
    img: Image.Image,
    cols: int,
    rows: int,
    *,
    art_mode: str = "ascii",
    cell_px: tuple[int, int] | None = None,
) -> bytes:
    """Render an image into a transparent RGBA PNG with ultra-dense micro-ASCII or HD art."""
    cols = max(1, int(cols))
    rows = max(1, int(rows))
    cw, ch = cell_px if cell_px is not None else query_cell_size()
    cw = max(4, int(cw))
    ch = max(8, int(ch))

    box_w = min(2048, cols * cw)
    box_h = min(2048, rows * ch)
    side = max(16, min(box_w, box_h))
    ox = (box_w - side) // 2
    oy = (box_h - side) // 2

    sq = _center_square(img)
    canvas = Image.new("RGBA", (box_w, box_h), (0, 0, 0, 0))

    if art_mode == "hd":
        fg = sq.resize((side, side), Image.Resampling.LANCZOS)
        canvas.alpha_composite(fg, (ox, oy))
        return _encode_png(canvas)

    font_px = max(6, min(10, round(side / 56)))
    font = _find_mono_font(font_px)
    bbox = font.getbbox("M")
    gw = max(4, bbox[2] - bbox[0])
    gh = max(6, round(font_px * 1.12))

    gx = max(16, side // gw)
    gy = max(12, side // gh)
    step_x = side / gx
    step_y = side / gy

    color_grid = sq.resize((gx, gy), Image.Resampling.BILINEAR)
    c_px = color_grid.load()
    draw = ImageDraw.Draw(canvas)

    if art_mode == "braille":
        sub_grid = sq.convert("L").resize((gx * 2, gy * 4), Image.Resampling.BILINEAR)
        s_px = sub_grid.load()
        for y in range(gy):
            py = int(oy + y * step_y)
            sy0 = y * 4
            for x in range(gx):
                r, g, b, a = c_px[x, y]
                if a < 18:
                    continue
                sx0 = x * 2
                code = 0x2800
                for dx, dy, bit in _BRAILLE_BITS:
                    if s_px[sx0 + dx, sy0 + dy] > 76:
                        code |= bit
                if code == 0x2800:
                    continue
                lr, lg, lb = _lift_rgb(r, g, b)
                draw.text((int(ox + x * step_x), py), chr(code), fill=(lr, lg, lb, a), font=font)
        return _encode_png(canvas)

    ramp = _BLOCK_RAMP if art_mode == "blocks" else _ASCII_RAMP
    n_ramp = len(ramp) - 1
    for y in range(gy):
        py = int(oy + y * step_y)
        for x in range(gx):
            r, g, b, a = c_px[x, y]
            if a < 18:
                continue
            lum = (0.2126 * r + 0.7152 * g + 0.0722 * b) / 255.0
            idx = min(n_ramp, max(0, int(lum * n_ramp + 0.35)))
            glyph = ramp[idx]
            if glyph == " ":
                continue
            lr, lg, lb = _lift_rgb(r, g, b)
            draw.text((int(ox + x * step_x), py), glyph, fill=(lr, lg, lb, a), font=font)

    return _encode_png(canvas)


class KittyGraphicsController:
    """Thread-safe /dev/tty overlay emitter using the Kitty Graphics Protocol."""

    def __init__(self, tty_path: str = "/dev/tty", image_id: int = 4242) -> None:
        self.tty_path = tty_path
        self.image_id = int(image_id)
        self._visible = False

    @staticmethod
    def is_supported(tty_path: str = "/dev/tty") -> bool:
        if not (os.environ.get("KITTY_PID") or os.environ.get("KITTY_WINDOW_ID")):
            return False
        try:
            fd = os.open(tty_path, os.O_WRONLY | os.O_NOCTTY)
            os.close(fd)
            return True
        except OSError:
            return False

    def _write_tty(self, data: bytes) -> bool:
        try:
            fd = os.open(self.tty_path, os.O_WRONLY | os.O_NOCTTY)
        except OSError:
            return False
        try:
            view = memoryview(data)
            sent = 0
            while sent < len(view):
                n = os.write(fd, view[sent:])
                if n <= 0:
                    return False
                sent += n
            return True
        except OSError:
            return False
        finally:
            os.close(fd)

    def display_png(
        self,
        png_bytes: bytes,
        *,
        col: int,
        row: int,
        cols: int,
        rows: int,
        image_id: int | None = None,
    ) -> bool:
        """Display PNG bytes at 0-based terminal cell rect ``(col, row, cols, rows)``."""
        if not png_bytes or cols <= 0 or rows <= 0:
            return False
        iid = int(self.image_id if image_id is None else image_id)
        b64 = base64.standard_b64encode(png_bytes)
        chunk_size = 4096
        chunks = [b64[i : i + chunk_size] for i in range(0, len(b64), chunk_size)] or [b""]

        parts: list[bytes] = [f"\x1b7\x1b[{int(row) + 1};{int(col) + 1}H".encode("ascii")]
        last = len(chunks) - 1
        for idx, chunk in enumerate(chunks):
            m = 0 if idx == last else 1
            if idx == 0:
                hdr = f"a=T,f=100,i={iid},p=1,c={int(cols)},r={int(rows)},C=1,q=2,m={m}"
            else:
                hdr = f"m={m}"
            parts.append(b"\x1b_G" + hdr.encode("ascii") + b";" + chunk + b"\x1b\\")
        parts.append(b"\x1b8")

        ok = self._write_tty(b"".join(parts))
        if ok:
            self._visible = True
        return ok

    def clear(self, image_id: int | None = None, *, force: bool = False) -> bool:
        """Delete the active Kitty Graphics placement if visible."""
        if not self._visible and not force:
            return False
        iid = int(self.image_id if image_id is None else image_id)
        seq = f"\x1b_Ga=d,d=I,i={iid},q=2\x1b\\".encode("ascii")
        ok = self._write_tty(seq)
        self._visible = False
        return ok
