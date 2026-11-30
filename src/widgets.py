"""Transparent 60-FPS Line-API ASCII widgets with full mouse control."""

from __future__ import annotations

import math
import random
import time
from typing import TYPE_CHECKING, Any, Optional

from PIL import Image
from rich.cells import cell_len, set_cell_size
from rich.segment import Segment
from rich.style import Style
from rich.text import Text
from textual import work
from textual.binding import Binding
from textual.color import Color
from textual.events import (
    Click,
    Leave,
    MouseDown,
    MouseMove,
    MouseScrollDown,
    MouseScrollUp,
    MouseUp,
)
from textual.geometry import Size
from textual.message import Message
from textual.scroll_view import ScrollView
from textual.strip import Strip
from textual.widget import Widget

from .ascii import (
    ART_MODES,
    _fg_style,
    bar,
    fetch_image,
    hex_rgb,
    render_cover_strips,
    render_vinyl_strips,
    resample,
)
from .banner import build_banner_5, clean_song_title, compress_5_to_3, scale_5_to_10
from .kitty_gfx import render_micro_ascii_png
from .models import Track, fmt_time
from .visuals import VisualAsset

if TYPE_CHECKING:
    from .app import MusicApp

VIZ_MODES = ("bars", "mirror", "wave")


# -- palette -------------------------------------------------------------------


def _mix(a: str, b: str, f: float) -> str:
    try:
        return Color.parse(a).blend(Color.parse(b), f).hex
    except Exception:  # noqa: BLE001
        return a


_PAL_CACHE: dict[tuple, dict[str, str]] = {}


def pal(widget: Widget) -> dict[str, str]:
    t = widget.app.current_theme
    key = (t.name, t.primary, t.secondary, t.accent, t.foreground, t.background)
    cached = _PAL_CACHE.get(key)
    if cached:
        return cached
    fg = t.foreground or "#e4e1e9"
    bg = t.background or "#0d0e13"
    primary = t.primary
    p = {
        "primary": primary,
        "secondary": t.secondary or primary,
        "accent": t.accent or primary,
        "fg": fg,
        "bg": bg,
        "muted": _mix(fg, bg, 0.42),
        "dim": _mix(fg, bg, 0.65),
        "hover_bg": _mix(bg, primary, 0.16),
        "hl": _mix(bg, primary, 0.30),
        "error": t.error or "#ffb4ab",
    }
    _PAL_CACHE.clear()
    _PAL_CACHE[key] = p
    return p


# -- buttons -------------------------------------------------------------------


class AsciiButton(Widget):
    """`[label]` - clickable, hover-highlighted, transparent background."""

    DEFAULT_CSS = """
    AsciiButton { width: auto; height: 1; margin: 0 1 0 0; background: transparent; }
    """

    def __init__(
        self,
        label: str,
        action: str,
        *,
        id: str | None = None,
        classes: str | None = None,
        tooltip: str | None = None,
    ) -> None:
        super().__init__(id=id, classes=classes)
        self.label = label
        self.action = action
        self.active = False
        self._hover = False
        self._flash_until: float = 0.0
        if tooltip:
            self.tooltip = tooltip

    def set(self, label: Optional[str] = None, active: Optional[bool] = None) -> None:
        changed_size = label is not None and cell_len(label) != cell_len(self.label)
        dirty = False
        if label is not None and label != self.label:
            self.label = label
            dirty = True
        if active is not None and active != self.active:
            self.active = active
            dirty = True
        if dirty:
            self.refresh(layout=changed_size)

    def get_content_width(self, container: Size, viewport: Size) -> int:
        return cell_len(self.label) + 2

    def get_content_height(self, container: Size, viewport: Size, width: int) -> int:
        return 1

    def render(self) -> Text:
        p = pal(self)
        if time.monotonic() < self._flash_until:
            inner = Style(color=p["bg"], bgcolor=p["primary"], bold=True)
            br = inner
        elif self._hover:
            inner = Style(color=p["bg"], bgcolor=p["accent"], bold=True)
            br = inner
        elif self.active:
            inner = Style(color=p["primary"], bold=True)
            br = Style(color=p["primary"])
        else:
            inner = Style(color=p["fg"])
            br = Style(color=p["muted"])
        t = Text(no_wrap=True, end="")
        t.append("[", br)
        t.append(self.label, inner)
        t.append("]", br)
        return t

    def on_enter(self) -> None:
        self._hover = True
        self.refresh()

    def on_leave(self, event: Leave) -> None:
        self._hover = False
        self.refresh()

    async def on_click(self, event: Click) -> None:
        event.stop()
        self._flash_until = time.monotonic() + 0.12
        self.refresh()
        self.set_timer(0.13, self.refresh)
        await self.app.run_action(self.action)


# -- scalable track banner + meta ----------------------------------------------


class TrackBanner(Widget):
    """Scalable big ASCII banner (Cyrillic + Latin) showing the current track title."""

    DEFAULT_CSS = "TrackBanner { height: 5; width: 1fr; background: transparent; }"

    def __init__(self, **kw: Any) -> None:
        super().__init__(**kw)
        self._raw_key: Optional[tuple] = None
        self._lines5: list[str] = []
        self._lines3: list[str] = []
        self._lines10: list[str] = []
        self._scroll_px: float = 0.0
        self._hold_secs: float = 1.25
        self._phase: float = 0.0
        self._phase_accum: float = 0.0
        self._reveal: float = 1.0

    def _active_lines(self) -> list[str]:
        h = self.size.height
        if h >= 10:
            return self._lines10
        if h >= 5:
            return self._lines5
        return self._lines3

    def step(self, playing: bool, dt: float = 1.0 / 60.0) -> None:
        dt = max(0.0, min(0.1, float(dt)))
        app: MusicApp = self.app  # type: ignore[assignment]
        tr = app.current
        key = (tr.title if tr else "", tr.artist if tr else "")
        if key != self._raw_key:
            self._raw_key = key
            song = clean_song_title(tr.title, tr.artist)[0] if tr else "TFVIMS"
            self._lines5 = build_banner_5(song)
            self._lines3 = compress_5_to_3(self._lines5)
            self._lines10 = scale_5_to_10(self._lines5)
            self._scroll_px = 0.0
            self._hold_secs = 1.25
            self._reveal = 0.0 if tr else 1.0
            self.refresh()
            return

        w = self.size.width
        active = self._active_lines()
        banner_w = len(active[0]) if active else 0
        dirty = False
        if self._reveal < 1.0:
            self._reveal = min(1.0, self._reveal + dt / 0.42)
            dirty = True
        if banner_w > w > 4:
            if self._hold_secs > 0.0:
                self._hold_secs = max(0.0, self._hold_secs - dt)
            else:
                prev_off = int(self._scroll_px)
                speed_px = 39.0 if self.size.height >= 10 else 22.8
                self._scroll_px += speed_px * dt
                gap = 12 if self.size.height >= 10 else 8
                if self._scroll_px >= banner_w + gap:
                    self._scroll_px = 0.0
                    self._hold_secs = 1.0
                if int(self._scroll_px) != prev_off:
                    dirty = True
        if playing:
            self._phase_accum += dt
            if self._phase_accum >= 0.1:
                self._phase += 2.5 * self._phase_accum
                self._phase_accum = 0.0
                dirty = True
        if dirty:
            self.refresh()

    def render_line(self, y: int) -> Strip:
        w, h = self.size.width, self.size.height
        if w <= 0 or y >= h:
            return Strip.blank(max(0, w))
        if not self._lines5:
            song = "TFVIMS"
            self._lines5 = build_banner_5(song)
            self._lines3 = compress_5_to_3(self._lines5)
            self._lines10 = scale_5_to_10(self._lines5)

        lines = self._active_lines()
        if y >= len(lines):
            return Strip.blank(w)

        raw = lines[y]
        bw = len(raw)
        gap_n = 12 if h >= 10 else 8
        if bw <= w:
            visible = raw + " " * (w - bw)
        else:
            gap = " " * gap_n
            loop = raw + gap + raw
            off = int(self._scroll_px) % (bw + gap_n)
            visible = loop[off : off + w].ljust(w)

        p = pal(self)
        c_pri = hex_rgb(p["primary"])
        c_acc = hex_rgb(p["accent"])
        c_sec = hex_rgb(p["secondary"])
        row_f = y / max(len(lines) - 1, 1)

        n = len(visible)
        rev_cols = n
        if self._reveal < 1.0:
            eased = 1.0 - (1.0 - self._reveal) ** 3
            rev_cols = max(1, min(n, int(w * eased)))

        segs: list[Segment] = []
        i = 0
        while i < rev_cols:
            if visible[i] == " ":
                j = i + 1
                while j < rev_cols and visible[j] == " ":
                    j += 1
                segs.append(Segment(" " * (j - i)))
                i = j
            elif self._reveal < 1.0 and i == rev_cols - 1:
                segs.append(Segment(visible[i], _fg_style(*c_acc, True)))
                i += 1
            else:
                j = i + 1
                limit = rev_cols - 1 if self._reveal < 1.0 else rev_cols
                while j < limit and visible[j] != " " and (j - i) < 4:
                    j += 1
                wave = 0.5 + 0.5 * math.sin(i * 0.09 - self._phase + row_f * 1.3)
                r = int(c_pri[0] * (1 - wave) + c_acc[0] * wave * (1 - row_f * 0.4) + c_sec[0] * wave * row_f * 0.4) & 0xFC
                g = int(c_pri[1] * (1 - wave) + c_acc[1] * wave * (1 - row_f * 0.4) + c_sec[1] * wave * row_f * 0.4) & 0xFC
                b = int(c_pri[2] * (1 - wave) + c_acc[2] * wave * (1 - row_f * 0.4) + c_sec[2] * wave * row_f * 0.4) & 0xFC
                segs.append(Segment(visible[i:j], _fg_style(r, g, b, True)))
                i = j
        if rev_cols < n:
            segs.append(Segment(" " * (n - rev_cols)))
        return Strip(segs)


class InfoPanel(Widget):
    """Clean artist + playback state summary below the big track banner."""

    DEFAULT_CSS = "InfoPanel { height: 2; width: 1fr; background: transparent; }"

    def __init__(self, compact: bool = False, **kw: Any) -> None:
        super().__init__(**kw)
        self.compact = compact
        self._track_key: Optional[str] = None
        self._reveal: float = 1.0

    def step(self, dt: float) -> None:
        app: MusicApp = self.app  # type: ignore[assignment]
        cur = app.current
        key = cur.webpage_url if cur else None
        if key != self._track_key:
            self._track_key = key
            self._reveal = 0.0 if key else 1.0
            self.refresh()
        elif self._reveal < 1.0:
            self._reveal = min(1.0, self._reveal + max(0.0, min(0.1, float(dt))) / 0.36)
            self.refresh()

    def render(self) -> Text:
        app: MusicApp = self.app  # type: ignore[assignment]
        p = pal(self)
        tr = app.current
        t = Text(no_wrap=True, overflow="ellipsis", end="")
        state_txt, state_col = app.state_label()
        if tr is None:
            t.append("[] idle", Style(color=p["muted"], bold=True))
            if not self.compact:
                t.append("  ::  press ", Style(color=p["dim"]))
                t.append("/", Style(color=p["accent"], bold=True))
                t.append(" to search youtube / soundcloud", Style(color=p["dim"]))
            return t

        fav = app.library.is_fav(tr)
        song, artist = clean_song_title(tr.title, tr.artist)
        shown_title = tr.title
        cursor = ""
        if self._reveal < 1.0 and shown_title:
            n_chars = max(1, min(len(shown_title), int(round(len(shown_title) * self._reveal))))
            if n_chars < len(shown_title):
                shown_title = shown_title[:n_chars]
                cursor = "▌"
        if self.compact:
            t.append(f"{state_txt}  ", Style(color=state_col, bold=True))
            t.append(shown_title, Style(color=p["primary"], bold=True))
            if cursor:
                t.append(cursor, Style(color=p["accent"], bold=True))
            if tr.artist:
                t.append(f"  ~ {tr.artist}", Style(color=p["muted"]))
            if fav:
                t.append("  [*]", Style(color=p["primary"], bold=True))
            return t

        # Line 1: full readable track title (especially helpful for symbols/long mixes)
        t.append(shown_title, Style(color=p["fg"], bold=True))
        if cursor:
            t.append(cursor, Style(color=p["accent"], bold=True))
        if fav:
            t.append("  [*]", Style(color=p["primary"], bold=True))
        t.append("\n")
        # Line 2: state :: artist :: source :: index
        t.append(state_txt, Style(color=state_col, bold=True))
        if artist or tr.artist:
            t.append(f"  ::  {tr.artist or artist}", Style(color=p["muted"]))
        t.append(f"  ::  {tr.source.lower()}", Style(color=p["dim"]))
        if app.queue and app.index >= 0:
            t.append(f"  [{app.index + 1}/{len(app.queue)}]", Style(color=p["dim"]))
        _ = song
        return t


# -- seek / volume -------------------------------------------------------------


class SeekBar(Widget):
    """` 1:23 [=======>--------] 4:10 ` - click, drag or scroll."""

    DEFAULT_CSS = "SeekBar { height: 1; width: 1fr; background: transparent; }"

    class Seek(Message):
        def __init__(self, frac: float) -> None:
            super().__init__()
            self.frac = frac

    def __init__(self, **kw: Any) -> None:
        super().__init__(**kw)
        self.pos = 0.0
        self.dur = 0.0
        self._drag: Optional[float] = None
        self._bar = (0, 1)
        self._pulse_t: float = 0.0
        self._pulse_idx: int = 0

    def step(self, playing: bool, dt: float) -> None:
        if not playing:
            return
        self._pulse_t += max(0.0, min(0.1, float(dt))) * 4.0
        idx = int(self._pulse_t) % 2
        if idx != self._pulse_idx:
            self._pulse_idx = idx
            self.refresh()

    def set_pos(self, pos: float, dur: float) -> None:
        if int(pos) != int(self.pos) or int(dur) != int(self.dur):
            self.pos, self.dur = pos, dur
            self.refresh()

    def render(self) -> Text:
        p = pal(self)
        w = self.size.width
        frac = self._drag if self._drag is not None else (self.pos / self.dur if self.dur else 0.0)
        shown = frac * self.dur if self._drag is not None else self.pos
        left = f"{fmt_time(shown if self.dur or shown else None):>6} "
        right = f" {fmt_time(self.dur) if self.dur else '--:--':<6}"
        bw = max(1, w - len(left) - len(right) - 2)
        self._bar = (len(left) + 1, bw)
        filled, head, rest = bar(frac, bw)
        head_ch = "»" if (head and self._pulse_idx == 1) else head
        t = Text(no_wrap=True, end="")
        t.append(left, Style(color=p["fg"]))
        t.append("[", Style(color=p["muted"]))
        t.append(filled, Style(color=p["primary"], bold=True))
        t.append(head_ch, Style(color=p["accent"], bold=True))
        t.append(rest, Style(color=p["dim"]))
        t.append("]", Style(color=p["muted"]))
        t.append(right, Style(color=p["muted"]))
        return t

    def _frac(self, x: int) -> float:
        start, width = self._bar
        return min(max((x - start) / max(width, 1), 0.0), 1.0)

    def on_mouse_down(self, event: MouseDown) -> None:
        if event.button == 1 and self.dur:
            self._drag = self._frac(event.x)
            self.capture_mouse()
            self.refresh()

    def on_mouse_move(self, event: MouseMove) -> None:
        if self._drag is not None:
            self._drag = self._frac(event.x)
            self.refresh()

    def on_mouse_up(self, event: MouseUp) -> None:
        if self._drag is not None:
            frac = self._drag
            self._drag = None
            self.release_mouse()
            self.post_message(self.Seek(frac))

    def on_mouse_scroll_up(self, event: MouseScrollUp) -> None:
        if self.dur:
            self.post_message(self.Seek(min(1.0, (self.pos + 5) / self.dur)))

    def on_mouse_scroll_down(self, event: MouseScrollDown) -> None:
        if self.dur:
            self.post_message(self.Seek(max(0.0, (self.pos - 5) / self.dur)))


class VolumeBar(Widget):
    """`vol [######.]  80%` - click, drag or scroll."""

    DEFAULT_CSS = "VolumeBar { height: 1; width: 18; background: transparent; }"

    class Changed(Message):
        def __init__(self, value: int) -> None:
            super().__init__()
            self.value = value

    MAX = 100

    def __init__(self, **kw: Any) -> None:
        super().__init__(**kw)
        self.value = 80
        self._drag = False
        self._bar = (5, 9)

    def set_value(self, v: int) -> None:
        if v != self.value:
            self.value = v
            self.refresh()

    def render(self) -> Text:
        p = pal(self)
        w = self.size.width
        suffix = f" {self.value:>3}%"
        bw = max(4, w - 5 - len(suffix) - 1)
        self._bar = (5, bw)
        filled, head, rest = bar(self.value / self.MAX, bw, fill="#", head="#", empty=".")
        t = Text(no_wrap=True, end="")
        t.append("vol ", Style(color=p["muted"]))
        t.append("[", Style(color=p["muted"]))
        t.append(filled + head, Style(color=p["accent"], bold=True))
        t.append(rest, Style(color=p["dim"]))
        t.append("]", Style(color=p["muted"]))
        t.append(suffix, Style(color=p["fg"]))
        return t

    def _value_at(self, x: int) -> int:
        start, width = self._bar
        frac = min(max((x - start + 1) / max(width, 1), 0.0), 1.0)
        return int(round(frac * self.MAX / 5) * 5)

    def _emit(self, v: int) -> None:
        v = max(0, min(self.MAX, v))
        self.set_value(v)
        self.post_message(self.Changed(v))

    def on_mouse_down(self, event: MouseDown) -> None:
        if event.button == 1:
            self._drag = True
            self.capture_mouse()
            self._emit(self._value_at(event.x))

    def on_mouse_move(self, event: MouseMove) -> None:
        if self._drag:
            self._emit(self._value_at(event.x))

    def on_mouse_up(self, event: MouseUp) -> None:
        if self._drag:
            self._drag = False
            self.release_mouse()

    def on_mouse_scroll_up(self, event: MouseScrollUp) -> None:
        event.stop()
        self._emit(self.value + 5)

    def on_mouse_scroll_down(self, event: MouseScrollDown) -> None:
        event.stop()
        self._emit(self.value - 5)


# -- 60 FPS transparent Line-API visualizer ------------------------------------


class Visualizer(Widget):
    """Locked 60-FPS transparent ASCII spectrum using direct Strip Line API."""

    DEFAULT_CSS = """
    Visualizer {
        height: 8;
        width: 1fr;
        background: transparent;
        border: ascii $secondary;
        border-title-color: $accent;
        border-title-align: right;
    }
    """

    RAMP = " .:-=+*#@"

    def __init__(self, mode: str = "bars", **kw: Any) -> None:
        super().__init__(**kw)
        self.mode = mode if mode in VIZ_MODES else "bars"
        self.values: list[float] = []
        self._peaks: list[float] = []
        self._smooth: list[float] = []
        self._sparks: list[list[float]] = []
        self._phase = 0.0
        self._dt = 1.0 / 60.0
        self._strips: list[Strip] = []
        self.border_title = f" viz:{self.mode} "
        self.tooltip = "click to switch visualizer style (m)"

    async def on_click(self, event: Click) -> None:
        event.stop()
        await self.app.run_action("cycle_viz")

    def set_mode(self, mode: str) -> None:
        self.mode = mode if mode in VIZ_MODES else "bars"
        self.border_title = f" viz:{self.mode} "
        self._rebuild()
        self.refresh()

    def step_audio(self, values: list[float], playing: bool, dt: float = 1.0 / 60.0) -> None:
        dt = max(0.0, min(0.1, float(dt)))
        if not playing and not self._sparks and all(v < 0.05 for v in self._smooth) and all(p < 0.05 for p in self._peaks):
            if self._strips:
                return
        self._dt = dt
        self.values = values
        self._phase += (6.6 * dt) if playing else 0.0
        self._rebuild()
        self.refresh()

    def on_resize(self) -> None:
        self._rebuild()
        self.refresh()

    def render_line(self, y: int) -> Strip:
        w = self.content_size.width
        if 0 <= y < len(self._strips):
            return self._strips[y]
        return Strip.blank(max(0, w))

    def _smooth_bars(self, nb: int, scale: float) -> list[float]:
        vals = resample(self.values, nb)
        if len(self._smooth) != nb:
            self._smooth = [0.0] * nb
            self._peaks = [0.0] * nb
        dt = self._dt
        frames_60 = dt * 60.0
        atk = 1.0 - (1.0 - 0.58) ** frames_60
        rel_exp = 1.0 - (1.0 - 0.22) ** frames_60
        rel_lin = 13.2 * dt
        peak_drop = 6.6 * dt
        for i, v in enumerate(vals):
            target = min(max(v, 0.0), 1.0) * scale
            s = self._smooth[i]
            # Fast attack, dt-normalized release
            s = s + (target - s) * atk if target > s else max(0.0, s - max(rel_lin, (s - target) * rel_exp))
            self._smooth[i] = s
            self._peaks[i] = max(s, self._peaks[i] - peak_drop)
        return self._smooth

    def _rebuild(self) -> None:
        w, h = self.content_size.width, self.content_size.height
        if w <= 0 or h <= 0:
            self._strips = []
            return
        p = pal(self)
        c_pri = hex_rgb(p["primary"])
        c_sec = hex_rgb(p["secondary"])
        c_acc = hex_rgb(p["accent"])
        c_hot = (
            min(255, int(c_acc[0] * 0.5 + 135)) & 0xFC,
            min(255, int(c_acc[1] * 0.5 + 135)) & 0xFC,
            min(255, int(c_acc[2] * 0.5 + 140)) & 0xFC,
        )

        if self.mode == "mirror" and h >= 4:
            self._strips = self._build_mirror(w, h, c_pri, c_sec, c_acc, c_hot)
        elif self.mode == "wave" and h >= 3:
            self._strips = self._build_wave(w, h, c_pri, c_sec, c_acc, c_hot)
        else:
            self._strips = self._build_bars(w, h, c_pri, c_sec, c_acc, c_hot)

    def _grad_style(
        self,
        frac: float,
        c_sec: tuple[int, int, int],
        c_pri: tuple[int, int, int],
        c_acc: tuple[int, int, int],
        c_hot: tuple[int, int, int],
        bold: bool = False,
    ) -> Style:
        if frac < 0.45:
            f = frac / 0.45
            a, b = c_sec, c_pri
        elif frac < 0.82:
            f = (frac - 0.45) / 0.37
            a, b = c_pri, c_acc
        else:
            f = (frac - 0.82) / 0.18
            a, b = c_acc, c_hot
        r = int(a[0] * (1 - f) + b[0] * f) & 0xFC
        g = int(a[1] * (1 - f) + b[1] * f) & 0xFC
        bl = int(a[2] * (1 - f) + b[2] * f) & 0xFC
        return _fg_style(r, g, bl, bold)

    def _build_bars(
        self,
        w: int,
        h: int,
        c_pri: tuple[int, int, int],
        c_sec: tuple[int, int, int],
        c_acc: tuple[int, int, int],
        c_hot: tuple[int, int, int],
    ) -> list[Strip]:
        # At micro-font widths (140+ cols), switch to crisp 1-col high-density bars!
        cell_stride = 2 if w >= 140 else 3
        col_w = 1 if w >= 140 else 2
        nb = max(1, (w + 1) // cell_stride)
        steps = len(self.RAMP) - 1
        total = h * steps
        smooth = self._smooth_bars(nb, total)

        # Sparks floating on transparent cells
        dt = self._dt
        alive: list[list[float]] = []
        spark_map: dict[tuple[int, int], float] = {}
        fade = 2.7 * dt
        for sp in self._sparks:
            sp[1] -= sp[2] * dt
            sp[3] -= fade
            if sp[3] > 0 and sp[1] >= 0:
                alive.append(sp)
                spark_map[(int(sp[0]), int(sp[1]))] = sp[3]
        self._sparks = alive

        spawn_p = 1.0 - (1.0 - 0.08) ** (dt * 60.0)
        for i in range(nb):
            s_val = smooth[i]
            if len(self._sparks) < 40 and s_val > total * 0.68 and random.random() < spawn_p:
                top_row = max(0, h - 1 - int(s_val / steps) - 1)
                self._sparks.append([float(i * cell_stride), float(top_row), random.uniform(6.0, 15.0), 1.0])

        dim_st = _fg_style(c_sec[0] // 2 & 0xFC, c_sec[1] // 2 & 0xFC, c_sec[2] // 2 & 0xFC)
        hot_st = _fg_style(*c_hot, True)
        row_styles = [
            self._grad_style(1.0 - row / max(h - 1, 1), c_sec, c_pri, c_acc, c_hot, row == 0)
            for row in range(h)
        ]

        strips: list[Strip] = []
        for row in range(h):
            level_base = (h - 1 - row) * steps
            st_row = row_styles[row]
            segs: list[Segment] = []
            x = 0
            for i in range(nb):
                fill = smooth[i] - level_base
                bar_w = min(col_w, w - x)
                if bar_w <= 0:
                    break
                if fill >= steps:
                    tip = fill < steps * 1.8
                    ch = "@" if tip else "#"
                    segs.append(Segment(ch * bar_w, hot_st if tip else st_row))
                elif fill > 0.35:
                    idx = max(1, min(steps, int(fill)))
                    segs.append(Segment(self.RAMP[idx] * bar_w, hot_st if idx > 5 else st_row))
                else:
                    peak = self._peaks[i] - level_base
                    if 0 < peak <= steps and self._peaks[i] > 1.2:
                        segs.append(Segment("=" * bar_w, hot_st))
                    elif row == h - 1:
                        segs.append(Segment("." * bar_w, dim_st))
                    else:
                        s0 = spark_map.get((x, row))
                        s1 = spark_map.get((x + 1, row)) if bar_w > 1 else None
                        if s0 or s1:
                            c0 = ("*" if (s0 or 0) > 0.55 else ".") if s0 else " "
                            c1 = (("*" if (s1 or 0) > 0.55 else ".") if s1 else " ") if bar_w > 1 else ""
                            segs.append(Segment(c0 + c1, hot_st))
                        else:
                            segs.append(Segment(" " * bar_w))
                x += bar_w
                if x < w:
                    segs.append(Segment(" "))
                    x += 1
            if x < w:
                segs.append(Segment(" " * (w - x)))
            strips.append(Strip(segs).simplify())
        return strips

    def _build_mirror(
        self,
        w: int,
        h: int,
        c_pri: tuple[int, int, int],
        c_sec: tuple[int, int, int],
        c_acc: tuple[int, int, int],
        c_hot: tuple[int, int, int],
    ) -> list[Strip]:
        nb = max(1, (w + 1) // 2)
        mid = h // 2
        half = max(1, mid)
        steps = len(self.RAMP) - 1
        smooth = self._smooth_bars(nb, half * steps)
        horizon_st = _fg_style(*c_acc, True)
        refl_st = _fg_style(int(c_sec[0] * 0.65) & 0xFC, int(c_sec[1] * 0.65) & 0xFC, int(c_sec[2] * 0.65) & 0xFC)

        strips: list[Strip] = []
        for row in range(h):
            segs: list[Segment] = []
            x = 0
            if row == mid:
                for _ in range(nb):
                    if x >= w:
                        break
                    segs.append(Segment("-", horizon_st))
                    x += 1
                    if x < w:
                        segs.append(Segment(" "))
                        x += 1
            elif row < mid:
                d = mid - row
                st = self._grad_style(d / half, c_pri, c_acc, c_hot, c_hot, d == half)
                for i in range(nb):
                    if x >= w:
                        break
                    fill = smooth[i] - (d - 1) * steps
                    ch = self.RAMP[min(steps, max(1, int(fill)))] if fill > 0.35 else " "
                    segs.append(Segment(ch, st) if ch != " " else Segment(" "))
                    x += 1
                    if x < w:
                        segs.append(Segment(" "))
                        x += 1
            else:
                d = row - mid
                for i in range(nb):
                    if x >= w:
                        break
                    fill = smooth[i] - (d - 1) * steps
                    ch = (":" if fill > steps * 0.6 else ".") if fill > 0.5 else " "
                    segs.append(Segment(ch, refl_st) if ch != " " else Segment(" "))
                    x += 1
                    if x < w:
                        segs.append(Segment(" "))
                        x += 1
            if x < w:
                segs.append(Segment(" " * (w - x)))
            strips.append(Strip(segs).simplify())
        return strips

    def _build_wave(
        self,
        w: int,
        h: int,
        c_pri: tuple[int, int, int],
        c_sec: tuple[int, int, int],
        c_acc: tuple[int, int, int],
        c_hot: tuple[int, int, int],
    ) -> list[Strip]:
        vals = resample(self.values, w) if self.values else [0.0] * w
        mid_y = (h - 1) / 2.0
        amp = max(1.0, (h - 1) * 0.45)
        grid_ch = [[" "] * w for _ in range(h)]
        grid_st: list[list[Optional[Style]]] = [[None] * w for _ in range(h)]

        st_hot = _fg_style(*c_hot, True)
        st_acc = _fg_style(*c_acc, True)
        st_pri = _fg_style(*c_pri)
        st_sec = _fg_style(*c_sec)
        bands = (
            (1.0, 0.10, 1.0, (st_hot, st_acc, st_pri), "@+:"),
            (0.68, 0.06, -1.35, (st_pri, st_sec, st_sec), "#*."),
        )
        for x in range(w):
            v = min(1.0, vals[x] * 1.25)
            env = math.sin(math.pi * (x + 0.5) / max(w, 1)) ** 0.45
            for gain, freq, speed, styles, glyphs in bands:
                yw = mid_y + math.sin(x * freq + self._phase * speed) * (v * gain * amp * env)
                for y in range(h):
                    dist = abs(y - yw)
                    if dist < 1.15:
                        k = min(2, int(dist / 1.15 * 3))
                        if grid_ch[y][x] == " " or k == 0:
                            grid_ch[y][x] = glyphs[k]
                            grid_st[y][x] = styles[k]

        strips: list[Strip] = []
        for y in range(h):
            segs = [
                Segment(grid_ch[y][x], grid_st[y][x]) if grid_st[y][x] else Segment(" ")
                for x in range(w)
            ]
            strips.append(Strip(segs).simplify())
        return strips


# -- aspect-locked transparent Cover -------------------------------------------


class Cover(Widget):
    """Aspect-locked 1:1 album cover rendered via direct transparent Strip Line API."""

    DEFAULT_CSS = """
    Cover {
        width: 1fr;
        height: 1fr;
        min-height: 8;
        background: transparent;
        border: ascii $primary;
        border-title-color: $accent;
        border-title-align: left;
        padding: 0 1;
    }
    """

    _img_cache: dict[str, Optional[Image.Image]] = {}

    def __init__(self, kitty_gfx: Any = None, **kw: Any) -> None:
        super().__init__(**kw)
        self.img: Optional[Image.Image] = None
        self._asset: Optional[VisualAsset] = None
        self._asset_key: Optional[str] = None
        self._frame_idx: int = 0
        self._frame_accum_ms: float = 0.0
        self._asset_strip_cache: dict[tuple, list[Strip]] = {}
        self._kitty_gfx = kitty_gfx
        self._kgfx_key: Optional[tuple] = None
        self._kgfx_png_cache: dict[tuple, bytes] = {}
        self.key: Optional[str] = None
        self.loading = False
        self.angle = 0.0
        self._rendered_key: Optional[tuple] = None
        self._strips: list[Strip] = []
        self.border_title = "cover"
        self.tooltip = "click to switch cover style: ascii / blocks / braille / hd (v)"

    def _active_kgfx(self) -> Any:
        if self._kitty_gfx is not None:
            return self._kitty_gfx
        app = getattr(self, "app", None)
        if app is not None and getattr(app, "kitty_ui", False):
            return getattr(app, "kitty_gfx", None)
        return None

    def clear_kitty_overlay(self) -> None:
        self._kgfx_key = None
        kgfx = self._active_kgfx()
        if kgfx is not None:
            kgfx.clear()

    async def on_click(self, event: Click) -> None:
        event.stop()
        await self.app.run_action("cycle_art")

    def on_hide(self) -> None:
        self.clear_kitty_overlay()

    def on_unmount(self) -> None:
        self.clear_kitty_overlay()

    def invalidate(self) -> None:
        self._rendered_key = None
        self._kgfx_key = None
        self._asset_strip_cache.clear()
        self._sync_title()
        self.refresh()

    def _sync_title(self) -> None:
        art_mode = getattr(self.app, "art_mode", "ascii")
        if self._asset is not None:
            self.border_title = f" cover:{art_mode} [custom] "
        else:
            self.border_title = f" cover:{art_mode}" + (" .. " if self.loading else " ")

    def set_image(self, img: Optional[Image.Image], key: Optional[str] = None) -> None:
        """Set a static track thumbnail image directly."""
        self._asset = None
        self._asset_key = None
        self._asset_strip_cache.clear()
        self._kgfx_key = None
        self.img = img
        if key is not None:
            self.key = key
        self.loading = False
        self._rendered_key = None
        self._sync_title()
        self.refresh()

    def set_visual_asset(self, asset: Optional[VisualAsset], key: Optional[str] = None) -> None:
        """Set a local static or animated VisualAsset (overrides track thumbnail when non-None)."""
        self._asset = asset
        self._asset_key = key or (asset.source_path if asset is not None else None)
        self._frame_idx = 0
        self._frame_accum_ms = 0.0
        self._asset_strip_cache.clear()
        self._kgfx_key = None
        self._rendered_key = None
        self._sync_title()
        self.refresh()

    def show(self, track: Optional[Track]) -> None:
        key = track.webpage_url if track else None
        if key == self.key:
            self._sync_title()
            return
        self.key = key
        self.img = None
        self._kgfx_key = None
        self._rendered_key = None
        self.loading = False
        if track is not None:
            if key in self._img_cache:
                self.img = self._img_cache[key]
            else:
                self.loading = True
                self._load(track)
        self._sync_title()
        self.refresh()

    @work(thread=True, exclusive=True, group="cover")
    def _load(self, track: Track) -> None:
        from .resolver import thumbnail_for

        img = None
        had_thumb = bool(track.thumbnail)
        url = thumbnail_for(track)
        if url:
            if not track.thumbnail:
                track.thumbnail = url
            img = fetch_image(url)
        self.app.call_from_thread(self._loaded, track.webpage_url, img, not had_thumb and bool(track.thumbnail))

    def _loaded(self, key: str, img: Optional[Image.Image], thumb_updated: bool = False) -> None:
        if len(self._img_cache) > 48:
            self._img_cache.pop(next(iter(self._img_cache)))
        self._img_cache[key] = img
        if key == self.key:
            self.img = img
            self.loading = False
            self._rendered_key = None
            self._sync_title()
            self.refresh()
        if thumb_updated:
            cb = getattr(self.app, "on_art_resolved", None)
            if cb is not None:
                cb()

    def step(self, playing: bool, dt: float = 1.0 / 60.0) -> None:
        dt = max(0.0, min(0.1, float(dt)))
        if self._asset is not None:
            n_frames = len(self._asset.frames)
            if n_frames > 1 and playing:
                self._frame_accum_ms += dt * 1000.0
                prev_idx = self._frame_idx
                dur_ms = max(20, self._asset.durations_ms[self._frame_idx])
                while self._frame_accum_ms >= dur_ms:
                    self._frame_accum_ms -= dur_ms
                    self._frame_idx = (self._frame_idx + 1) % n_frames
                    dur_ms = max(20, self._asset.durations_ms[self._frame_idx])
                if self._frame_idx != prev_idx:
                    self._rendered_key = None
                    self._kgfx_key = None
                    self.refresh()
            return
        if self.img is None and (playing or self.loading):
            self.angle += 4.8 * dt
            self._rendered_key = None
            self.refresh()

    def on_resize(self) -> None:
        self._rendered_key = None
        self._kgfx_key = None
        self._asset_strip_cache.clear()
        self._kgfx_png_cache.clear()
        self.refresh()

    def _ensure_strips(self) -> None:
        w, h = self.content_size.width, self.content_size.height
        if w <= 0 or h <= 0:
            self._strips = []
            if self._kgfx_key is not None:
                self.clear_kitty_overlay()
            return
        art_mode = getattr(self.app, "art_mode", "ascii")
        mode = art_mode if art_mode in ART_MODES else "ascii"
        kgfx = self._active_kgfx()
        has_media = (self._asset is not None and bool(self._asset.frames)) or self.img is not None
        if (
            kgfx is not None
            and has_media
            and self.is_mounted
            and self.visible
            and len(self.app.screen_stack) == 1
        ):
            creg = self.content_region
            if creg.width > 0 and creg.height > 0:
                if self._asset is not None and self._asset.frames:
                    idx = self._frame_idx % len(self._asset.frames)
                    src_key: Any = ("asset", self._asset_key)
                    pil_img = self._asset.frames[idx]
                else:
                    idx = 0
                    src_key = ("img", self.key)
                    pil_img = self.img  # type: ignore[assignment]
                kkey = (src_key, idx, creg.x, creg.y, creg.width, creg.height, mode)
                if kkey != self._kgfx_key:
                    self._kgfx_key = kkey
                    pkey = (src_key, idx, creg.width, creg.height, mode)
                    png = self._kgfx_png_cache.get(pkey)
                    if png is None:
                        png = render_micro_ascii_png(pil_img, creg.width, creg.height, art_mode=mode)
                        if len(self._kgfx_png_cache) >= 200:
                            self._kgfx_png_cache.pop(next(iter(self._kgfx_png_cache)))
                        self._kgfx_png_cache[pkey] = png
                    kgfx.display_png(png, col=creg.x, row=creg.y, cols=creg.width, rows=creg.height)
            rkey_blank = ("kgfx-blank", w, h)
            if rkey_blank != self._rendered_key:
                self._rendered_key = rkey_blank
                self._strips = [Strip.blank(w) for _ in range(h)]
            return
        if kgfx is not None and self._kgfx_key is not None:
            self.clear_kitty_overlay()

        if self._asset is not None and self._asset.frames:
            idx = self._frame_idx % len(self._asset.frames)
            rkey = ("asset", self._asset_key, idx, w, h, mode)
            if rkey != self._rendered_key:
                self._rendered_key = rkey
                cached = self._asset_strip_cache.get(rkey)
                if cached is None:
                    cached = render_cover_strips(self._asset.frames[idx], w, h, art_mode=mode)
                    self._asset_strip_cache[rkey] = cached
                self._strips = cached
            return
        if self.img is not None:
            rkey = ("img", self.key, w, h, mode)
            if rkey != self._rendered_key:
                self._rendered_key = rkey
                self._strips = render_cover_strips(self.img, w, h, art_mode=mode)
            return

        p = pal(self)
        rkey = ("vinyl", w, h, round(self.angle, 2), p["primary"], p["secondary"], p["accent"])
        if rkey != self._rendered_key:
            self._rendered_key = rkey
            self._strips = render_vinyl_strips(w, h, self.angle, p["primary"], p["secondary"], p["accent"])

    def render_line(self, y: int) -> Strip:
        w = self.content_size.width
        self._ensure_strips()
        if 0 <= y < len(self._strips):
            return self._strips[y]
        return Strip.blank(max(0, w))


# -- tabs ----------------------------------------------------------------------


class TabBar(Widget):
    DEFAULT_CSS = "TabBar { height: 1; width: auto; background: transparent; }"

    class Selected(Message):
        def __init__(self, key: str) -> None:
            super().__init__()
            self.key = key

    def __init__(self, tabs: list[tuple[str, str]], **kw: Any) -> None:
        super().__init__(**kw)
        self.tabs = tabs
        self.active = tabs[0][0]
        self.counts: dict[str, int] = {}
        self._zones: list[tuple[int, int, str]] = []
        self._hover: Optional[str] = None

    def _labels(self) -> list[tuple[str, str]]:
        out = []
        for i, (key, label) in enumerate(self.tabs):
            c = self.counts.get(key)
            out.append((key, f"{i + 1}:{label}" + (f" {c}" if c else "")))
        return out

    def get_content_width(self, container: Size, viewport: Size) -> int:
        return sum(cell_len(l) + 3 for _, l in self._labels())

    def get_content_height(self, container: Size, viewport: Size, width: int) -> int:
        return 1

    def update_state(self, active: str, counts: dict[str, int]) -> None:
        if active != self.active or counts != self.counts:
            relayout = counts != self.counts
            self.active, self.counts = active, dict(counts)
            self.refresh(layout=relayout)

    def render(self) -> Text:
        p = pal(self)
        t = Text(no_wrap=True, end="")
        self._zones = []
        x = 0
        for key, label in self._labels():
            seg = f"[{label}]"
            if key == self.active:
                st = Style(color=p["bg"], bgcolor=p["primary"], bold=True)
            elif key == self._hover:
                st = Style(color=p["bg"], bgcolor=p["accent"])
            else:
                st = Style(color=p["muted"])
            t.append(seg, st)
            t.append(" ")
            self._zones.append((x, x + len(seg), key))
            x += len(seg) + 1
        return t

    def _key_at(self, x: int) -> Optional[str]:
        for a, b, key in self._zones:
            if a <= x < b:
                return key
        return None

    def on_click(self, event: Click) -> None:
        key = self._key_at(event.x)
        if key:
            self.post_message(self.Selected(key))

    def on_mouse_move(self, event: MouseMove) -> None:
        key = self._key_at(event.x)
        if key != self._hover:
            self._hover = key
            self.refresh()

    def on_leave(self, event: Leave) -> None:
        self._hover = None
        self.refresh()


# -- transparent track list ----------------------------------------------------

ZONES: dict[str, list[tuple[str, str]]] = {
    "queue": [("*", "fav"), ("L", "pl"), ("x", "remove")],
    "search": [("+", "enqueue"), ("*", "fav"), ("L", "pl")],
    "favs": [("+", "enqueue"), ("L", "pl"), ("x", "remove")],
    "playlist": [("+", "enqueue"), ("*", "fav"), ("x", "remove")],
    "lists": [(">", "play"), ("+", "enqueue"), ("x", "remove")],
}

EMPTY_HINT = {
    "queue": "queue is empty  ::  press / and search, or paste a url",
    "search": "no results yet  ::  type a query above and hit enter",
    "favs": "no favorites yet  ::  click [*] on any track",
    "lists": "no playlists  ::  [new] or [import url] above",
    "playlist": "playlist is empty  ::  add tracks with [L] from other tabs",
}


class TrackList(ScrollView, can_focus=True, inherit_bindings=False):
    """Transparent Line-API list of tracks (or playlists) with ASCII action zones."""

    DEFAULT_CSS = """
    TrackList {
        height: 1fr;
        background: transparent;
        overflow-x: hidden;
        overflow-y: auto;
        scrollbar-size-vertical: 1;
        scrollbar-color: $primary 55%;
        scrollbar-background: transparent;
    }
    """

    BINDINGS = [
        Binding("up,k", "cursor(-1)", "up", show=False),
        Binding("down,j", "cursor(1)", "down", show=False),
        Binding("pageup", "cursor(-10)", show=False),
        Binding("pagedown", "cursor(10)", show=False),
        Binding("home,g", "jump(0)", show=False),
        Binding("end,G", "jump(-1)", show=False),
        Binding("enter", "emit('activate')", "play", show=False),
        Binding("a", "emit('enqueue')", "add", show=False),
        Binding("f", "emit('fav')", "fav", show=False),
        Binding("l", "emit('pl')", "to list", show=False),
        Binding("d,delete", "emit('remove')", "remove", show=False),
        Binding("K", "emit('move_up')", show=False),
        Binding("J", "emit('move_down')", show=False),
    ]

    class Activated(Message):
        def __init__(self, index: int, action: str) -> None:
            super().__init__()
            self.index = index
            self.action = action

    def __init__(self, **kw: Any) -> None:
        super().__init__(**kw)
        self.mode = "queue"
        self.items: list[Any] = []
        self.cursor = 0
        self.playing = -1
        self.hover = -1

    def set_items(self, items: list[Any], mode: str, playing: int = -1, cursor: Optional[int] = None) -> None:
        self.items = items
        self.mode = mode
        self.playing = playing
        if cursor is not None:
            self.cursor = cursor
        self.cursor = max(0, min(self.cursor, len(items) - 1)) if items else 0
        self.virtual_size = Size(0, len(items))
        self._ensure_visible()
        self.refresh()

    @property
    def _width(self) -> int:
        return self.scrollable_content_region.width

    def _layout(self, w: int) -> tuple[int, int, int, int]:
        zones = ZONES.get(self.mode, [])
        zw = 1 + 4 * len(zones)
        fixed = 2 + 4 + 7 + zw
        rest = max(12, w - fixed)
        tw = max(6, int(rest * 0.66))
        aw = rest - tw
        zstart = 2 + 4 + tw + aw + 7 + 1
        return tw, aw, zw, zstart

    def header_text(self, w: int) -> Text:
        p = pal(self)
        tw, aw, _, _ = self._layout(w)
        name = "playlist" if self.mode == "lists" else "title"
        second = "size" if self.mode == "lists" else "artist"
        acts = "".join(f" {g}  " for g, _ in ZONES.get(self.mode, []))
        s = "  " + f"{'#':>3} " + set_cell_size(name, tw) + set_cell_size(second, aw) + f"{'time':>6}  " + acts
        return Text(set_cell_size(s, w), Style(color=p["muted"], bold=True), no_wrap=True, end="")

    def _zone_at(self, x: int) -> Optional[str]:
        _, _, _, zstart = self._layout(self._width)
        for k, (_, action) in enumerate(ZONES.get(self.mode, [])):
            a = zstart + 4 * k
            if a <= x < a + 3:
                return action
        return None

    def render_line(self, y: int) -> Strip:
        w = self._width
        idx = y + int(self.scroll_offset.y)
        p = pal(self)
        if idx >= len(self.items):
            if not self.items and y == 1:
                hint = EMPTY_HINT.get(self.mode, "")
                return Strip([Segment(f"  {hint}", Style(color=p["muted"], italic=True))]).adjust_cell_length(w)
            return Strip.blank(w)
        return self._render_row(idx, w, p)

    def _render_row(self, i: int, w: int, p: dict[str, str]) -> Strip:
        item = self.items[i]
        tw, aw, _, _ = self._layout(w)
        # Non-selected rows keep bgcolor=None so Hyprland glass blur shows through!
        if i == self.cursor and self.has_focus:
            bg: Optional[str] = p["hl"]
        elif i == self.hover or i == self.cursor:
            bg = p["hover_bg"]
        else:
            bg = None
        playing = i == self.playing

        if isinstance(item, Track):
            title, second = item.title, item.artist
            dur = fmt_time(item.duration) if item.duration else ""
            fav = self.app.library.is_fav(item)  # type: ignore[attr-defined]
        else:
            name, count, total = item
            title, second = name, f"{count} tracks"
            dur = fmt_time(total) if total else ""
            fav = False

        S = (lambda **kw: Style(bgcolor=bg, **kw)) if bg else (lambda **kw: Style(**kw))
        base_pad = Style(bgcolor=bg) if bg else None
        segs = [
            Segment(">>" if playing else "  ", S(color=p["accent"], bold=True)),
            Segment(f"{i + 1:>3} ", S(color=p["muted"])),
            Segment(set_cell_size(title, tw - 1) + " ", S(color=p["primary"] if playing else p["fg"], bold=playing)),
            Segment(set_cell_size(second, aw - 1) + " ", S(color=p["muted"])),
            Segment(f"{dur:>6} ", S(color=p["muted"])),
            Segment(" ", S()),
        ]
        for glyph, action in ZONES.get(self.mode, []):
            if action == "fav":
                st = S(color=p["primary"], bold=True) if fav else S(color=p["dim"])
            elif action == "remove":
                st = S(color=p["error"])
            else:
                st = S(color=p["accent"])
            segs.append(Segment(f"[{glyph}]", st))
            segs.append(Segment(" ", S()))
        return Strip(segs).adjust_cell_length(w, base_pad)

    def _ensure_visible(self) -> None:
        h = self.scrollable_content_region.height
        if h <= 0:
            return
        top = int(self.scroll_offset.y)
        if self.cursor < top:
            self.scroll_to(y=self.cursor, animate=False)
        elif self.cursor >= top + h:
            self.scroll_to(y=self.cursor - h + 1, animate=False)

    def move(self, idx: int) -> None:
        if not self.items:
            return
        self.cursor = max(0, min(idx, len(self.items) - 1))
        self._ensure_visible()
        self.refresh()

    def action_cursor(self, delta: int) -> None:
        self.move(self.cursor + delta)

    def action_jump(self, idx: int) -> None:
        self.move(idx if idx >= 0 else len(self.items) - 1)

    def action_emit(self, action: str) -> None:
        if self.items:
            self.post_message(self.Activated(self.cursor, action))

    def _row_at(self, y: int) -> int:
        return y + int(self.scroll_offset.y)

    def on_click(self, event: Click) -> None:
        idx = self._row_at(event.y)
        if not (0 <= idx < len(self.items)):
            return
        self.cursor = idx
        self.focus()
        zone = self._zone_at(event.x)
        if event.button == 3:
            zone = zone or "pl"
        self.refresh()
        self.post_message(self.Activated(idx, zone or "activate"))

    def on_mouse_move(self, event: MouseMove) -> None:
        idx = self._row_at(event.y)
        if idx != self.hover:
            self.hover = idx
            self.refresh()

    def on_leave(self, event: Leave) -> None:
        self.hover = -1
        self.refresh()

    def on_focus(self) -> None:
        self.refresh()

    def on_blur(self) -> None:
        self.refresh()

    def on_resize(self) -> None:
        self._ensure_visible()
        notify = getattr(self.app, "_on_layout_change", None)
        if notify is not None:
            notify()
