"""Transparent karaoke LyricsView and compact LyricTicker widgets."""

from __future__ import annotations

from typing import Any, Callable, Optional

from rich.cells import cell_len, set_cell_size
from rich.segment import Segment
from rich.style import Style
from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.events import Click, Leave, MouseMove
from textual.geometry import Size
from textual.message import Message
from textual.scroll_view import ScrollView
from textual.strip import Strip
from textual.widget import Widget

from .lyrics import LyricLine, LyricsResult, active_line_index
from .widgets import AsciiButton, pal

_LOAD_SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"


class _ActionBtn(AsciiButton):
    """AsciiButton that invokes a local callback instead of an App action."""

    def __init__(
        self,
        label: str,
        on_press: Callable[[], None],
        *,
        id: str | None = None,
        tooltip: str | None = None,
    ) -> None:
        super().__init__(label, action="", id=id, tooltip=tooltip)
        self._on_press = on_press

    async def on_click(self, event: Click) -> None:
        event.stop()
        self._on_press()


class _StatusLabel(Widget):
    """Transparent provenance/status label for the LyricsView header."""

    DEFAULT_CSS = "_StatusLabel { width: 1fr; height: 1; background: transparent; }"

    def __init__(self, text: str = "no track", **kw: Any) -> None:
        super().__init__(**kw)
        self._text = text

    def set_text(self, text: str) -> None:
        if text != self._text:
            self._text = text
            self.refresh()

    def render(self) -> Text:
        p = pal(self)
        return Text(self._text, Style(color=p["muted"], bold=True), no_wrap=True, overflow="ellipsis", end="")


class _LyricsScroll(ScrollView, can_focus=True):
    """Transparent Line-API scrollable karaoke canvas."""

    DEFAULT_CSS = """
    _LyricsScroll {
        height: 1fr;
        width: 1fr;
        background: transparent;
        overflow-x: hidden;
        overflow-y: auto;
        scrollbar-size-vertical: 1;
        scrollbar-color: $primary 55%;
        scrollbar-background: transparent;
    }
    """

    def __init__(self, on_seek: Callable[[float], None], **kw: Any) -> None:
        super().__init__(**kw)
        self._on_seek = on_seek
        self.lines: list[LyricLine] = []
        self.active_idx: int = -1
        self.hover_idx: int = -1
        self.empty_message: str = "no synced lyrics"
        self._pos: float = 0.0
        self._last_sweep_key: tuple[int, int] = (-1, -1)
        self._reveal_t: float = 1.0
        self._reveal_dur: float = 0.35
        self._loading: bool = False
        self._spin_t: float = 0.0

    def _active_sweep_chars(self, idx: int, text: str) -> int:
        if not (0 <= idx < len(self.lines)) or not text:
            return len(text)
        t_cur = self.lines[idx][0]
        t_next = self.lines[idx + 1][0] if idx + 1 < len(self.lines) else t_cur + 4.0
        dur = max(0.3, t_next - t_cur)
        frac = max(0.0, min(1.0, (self._pos - t_cur) / dur))
        return max(1, min(len(text), int(round(frac * len(text)))))

    def set_data(self, lines: list[LyricLine], empty_message: str = "no synced lyrics") -> None:
        self.lines = list(lines)
        self.active_idx = -1
        self.hover_idx = -1
        self._pos = 0.0
        self._last_sweep_key = (-1, -1)
        self._reveal_t = 1.0
        self._reveal_dur = 0.35
        self.empty_message = empty_message
        self.virtual_size = Size(0, len(self.lines))
        self.scroll_to(y=0, animate=False)
        self.refresh()

    def set_position(self, pos: float) -> None:
        self._pos = float(pos)
        idx = active_line_index(self.lines, self._pos)
        if idx != self.active_idx:
            self.set_active(idx)
            self._last_sweep_key = (
                idx,
                self._active_sweep_chars(idx, self.lines[idx][1]) if 0 <= idx < len(self.lines) else -1,
            )
            return
        if 0 <= idx < len(self.lines) and self._reveal_t >= self._reveal_dur:
            sweep_n = self._active_sweep_chars(idx, self.lines[idx][1])
            key = (idx, sweep_n)
            if key != self._last_sweep_key:
                self._last_sweep_key = key
                self.refresh()

    def set_active(self, idx: int) -> None:
        if idx == self.active_idx:
            return
        self.active_idx = idx
        if 0 <= idx < len(self.lines):
            self._reveal_t = 0.0
            self._reveal_dur = min(0.45, max(0.18, len(self.lines[idx][1]) * 0.014))
        else:
            self._reveal_t = 1.0
        h = self.scrollable_content_region.height
        if h > 0 and 0 <= idx < len(self.lines):
            target_y = max(0, idx - (h // 2))
            self.scroll_to(y=target_y, animate=True)
        self.refresh()

    def step(self, dt: float) -> None:
        dt = max(0.0, min(0.1, float(dt)))
        if self._loading and not self.lines:
            prev = int(self._spin_t) % len(_LOAD_SPINNER)
            self._spin_t += dt * 10.0
            if int(self._spin_t) % len(_LOAD_SPINNER) != prev:
                self.refresh()
        if 0 <= self.active_idx < len(self.lines) and self._reveal_t < self._reveal_dur:
            self._reveal_t = min(self._reveal_dur, self._reveal_t + dt)
            self.refresh()

    def render_line(self, y: int) -> Strip:
        w = max(0, self.scrollable_content_region.width)
        if w <= 0:
            return Strip.blank(0)

        p = pal(self)
        if not self.lines:
            h = self.scrollable_content_region.height
            if y == max(0, h // 2):
                if self._loading:
                    sp = _LOAD_SPINNER[int(self._spin_t) % len(_LOAD_SPINNER)]
                    msg = f"{sp} {self.empty_message}"
                else:
                    msg = self.empty_message
                if cell_len(msg) > w - 2:
                    msg = set_cell_size(msg, max(1, w - 3)) + "…"
                pad_l = max(0, (w - cell_len(msg)) // 2)
                pad_r = max(0, w - pad_l - cell_len(msg))
                return Strip([
                    Segment(" " * pad_l),
                    Segment(msg, Style(color=p["accent"] if self._loading else p["muted"], italic=not self._loading)),
                    Segment(" " * pad_r),
                ])
            return Strip.blank(w)

        idx = y + int(self.scroll_offset.y)
        if idx < 0 or idx >= len(self.lines):
            return Strip.blank(w)

        _, text = self.lines[idx]
        if idx == self.active_idx:
            max_w = max(1, w - 8)
            shown = text
            if cell_len(shown) > max_w:
                shown = set_cell_size(shown, max(1, max_w - 1)) + "…"
            framed_full = f"› {shown} ‹"
            cw_full = cell_len(framed_full)
            pad_l = max(0, (w - cw_full) // 2)
            st_done = Style(color=p["accent"], bold=True)
            st_rest = Style(color=p["primary"], bold=True)
            st_edge = Style(color=p["muted"], bold=True)
            if self._reveal_t < self._reveal_dur and shown:
                frac_t = max(0.0, min(1.0, self._reveal_t / max(0.01, self._reveal_dur)))
                typed_n = max(1, min(len(shown), int(round(len(shown) * frac_t))))
                typed_str = shown[:typed_n]
                cur_ch = "▌" if typed_n < len(shown) else ""
                inner_cw = cell_len(typed_str) + cell_len(cur_ch)
                pad_r = max(0, w - pad_l - 2 - inner_cw - 2)
                segs = [
                    Segment(" " * pad_l),
                    Segment("› ", st_edge),
                    Segment(typed_str, st_done),
                ]
                if cur_ch:
                    segs.append(Segment(cur_ch, st_rest))
                segs.append(Segment(" ‹", st_edge))
                segs.append(Segment(" " * pad_r))
                return Strip(segs)

            pad_r = max(0, w - pad_l - cw_full)
            split = self._active_sweep_chars(idx, shown)
            return Strip([
                Segment(" " * pad_l),
                Segment("› ", st_edge),
                Segment(shown[:split], st_done),
                Segment(shown[split:], st_rest),
                Segment(" ‹", st_edge),
                Segment(" " * pad_r),
            ])

        max_w = max(1, w - 4)
        shown = text
        if cell_len(shown) > max_w:
            shown = set_cell_size(shown, max(1, max_w - 1)) + "…"

        if idx == self.hover_idx:
            style = Style(color=p["primary"], underline=True)
        elif self.active_idx >= 0:
            dist = abs(idx - self.active_idx)
            if dist == 1:
                style = Style(color=p["fg"])
            elif dist == 2:
                style = Style(color=p["muted"])
            else:
                style = Style(color=p["dim"])
        else:
            style = Style(color=p["fg"])

        cw = cell_len(shown)
        pad_l = max(0, (w - cw) // 2)
        pad_r = max(0, w - pad_l - cw)
        return Strip([
            Segment(" " * pad_l),
            Segment(shown, style),
            Segment(" " * pad_r),
        ])

    def on_click(self, event: Click) -> None:
        idx = event.y + int(self.scroll_offset.y)
        if 0 <= idx < len(self.lines):
            event.stop()
            self._on_seek(self.lines[idx][0])

    def on_mouse_move(self, event: MouseMove) -> None:
        idx = event.y + int(self.scroll_offset.y)
        new_hover = idx if 0 <= idx < len(self.lines) else -1
        if new_hover != self.hover_idx:
            self.hover_idx = new_hover
            self.refresh()

    def on_leave(self, event: Leave) -> None:
        if self.hover_idx != -1:
            self.hover_idx = -1
            self.refresh()


class LyricsView(Vertical):
    """Transparent karaoke display with provenance header and offset controls."""

    DEFAULT_CSS = """
    LyricsView {
        height: 1fr;
        width: 1fr;
        background: transparent;
    }
    LyricsView > #lyrics-header {
        height: 1;
        width: 1fr;
        background: transparent;
        margin-bottom: 1;
    }
    """

    class SeekTo(Message):
        """Posted when the user clicks a lyric line."""

        def __init__(self, seconds: float) -> None:
            super().__init__()
            self.seconds = seconds

    class OffsetChanged(Message):
        """Posted when the user adjusts the manual lyric timing offset."""

        def __init__(self, offset_ms: int) -> None:
            super().__init__()
            self.offset_ms = offset_ms

    class ToggleYtAuto(Message):
        """Posted when the user toggles YouTube auto-caption fallback."""

        def __init__(self, enabled: bool) -> None:
            super().__init__()
            self.enabled = enabled

    def __init__(self, allow_yt_auto: bool = True, **kw: Any) -> None:
        super().__init__(**kw)
        self._result: Optional[LyricsResult] = None
        self._offset_ms: int = 0
        self._allow_yt_auto: bool = allow_yt_auto
        self._status = _StatusLabel("lyrics :: idle", id="lyrics-status")
        self._btn_minus = _ActionBtn("offset -100ms", lambda: self.nudge_offset(-100), id="lyrics-off-minus")
        self._btn_zero = _ActionBtn("0", self.reset_offset, id="lyrics-off-zero")
        self._btn_plus = _ActionBtn("+100ms", lambda: self.nudge_offset(100), id="lyrics-off-plus")
        self._btn_yt = _ActionBtn("yt-cc", self._toggle_yt_cc, id="lyrics-yt-cc")
        self._btn_yt.active = allow_yt_auto
        self._scroll = _LyricsScroll(self._emit_seek, id="lyrics-scroll")

    def compose(self) -> ComposeResult:
        with Horizontal(id="lyrics-header"):
            yield self._status
            yield self._btn_minus
            yield self._btn_zero
            yield self._btn_plus
            yield self._btn_yt
        yield self._scroll

    def _emit_seek(self, seconds: float) -> None:
        self.post_message(self.SeekTo(seconds))

    def _update_offset_label(self) -> None:
        sign = "+" if self._offset_ms > 0 else ""
        label = f"{sign}{self._offset_ms}ms" if self._offset_ms != 0 else "0"
        self._btn_zero.set(label=label, active=self._offset_ms != 0)

    def _toggle_yt_cc(self) -> None:
        self._allow_yt_auto = not self._allow_yt_auto
        self._btn_yt.set(active=self._allow_yt_auto)
        self.post_message(self.ToggleYtAuto(self._allow_yt_auto))

    def set_loading(self, status: str = "loading...") -> None:
        self._result = None
        self._scroll._loading = True
        self._scroll._spin_t = 0.0
        self._status.set_text(f"lyrics :: {status}")
        self._scroll.set_data([], empty_message=status)

    def set_lyrics(self, result: Optional[LyricsResult], offset_ms: int = 0) -> None:
        self._result = result
        self._scroll._loading = False
        self._offset_ms = int(offset_ms)
        self._update_offset_label()
        if result is None:
            self._status.set_text("lyrics :: idle")
            self._scroll.set_data([], empty_message="no track playing")
            return

        detail = result.status_detail or result.source
        self._status.set_text(f"lyrics :: {detail}")
        empty_msg = detail if not result.lines else "no synced lyrics"
        self._scroll.set_data(result.lines, empty_message=empty_msg)

    def update_position(self, pos: float) -> None:
        if not self._scroll.lines:
            return
        self._scroll.set_position(pos)

    def step(self, dt: float) -> None:
        self._scroll.step(dt)

    def nudge_offset(self, delta_ms: int) -> None:
        self._offset_ms += int(delta_ms)
        self._update_offset_label()
        self.post_message(self.OffsetChanged(self._offset_ms))

    def reset_offset(self) -> None:
        if self._offset_ms != 0:
            self._offset_ms = 0
            self._update_offset_label()
            self.post_message(self.OffsetChanged(0))

    @property
    def offset_ms(self) -> int:
        return self._offset_ms


class LyricTicker(Widget):
    """Compact 1-line transparent synced lyric ribbon for the left deck."""

    DEFAULT_CSS = "LyricTicker { height: 1; width: 1fr; background: transparent; }"

    def __init__(self, **kw: Any) -> None:
        super().__init__(**kw)
        self._lines: list[LyricLine] = []
        self._active_idx: int = -1
        self._glyph_tick: int = 0
        self._reveal_t: float = 1.0
        self._reveal_dur: float = 0.32

    def set_lyrics(self, lines: list[LyricLine]) -> None:
        self._lines = list(lines)
        self._active_idx = -1
        self._reveal_t = 1.0
        self._reveal_dur = 0.32
        self.refresh()

    def clear(self) -> None:
        if self._lines or self._active_idx != -1:
            self._lines = []
            self._active_idx = -1
            self._reveal_t = 1.0
            self.refresh()

    def update_position(self, pos: float) -> None:
        if not self._lines:
            return
        idx = active_line_index(self._lines, pos)
        beat = int(max(0.0, pos) * 2.0) % 2
        if idx != self._active_idx:
            self._active_idx = idx
            if 0 <= idx < len(self._lines):
                line = self._lines[idx][1]
                self._reveal_t = 0.0
                self._reveal_dur = min(0.40, max(0.16, len(line) * 0.012))
            else:
                self._reveal_t = 1.0
            self._glyph_tick = beat
            self.refresh()
        elif beat != self._glyph_tick:
            self._glyph_tick = beat
            self.refresh()

    def step(self, dt: float) -> None:
        dt = max(0.0, min(0.1, float(dt)))
        if 0 <= self._active_idx < len(self._lines) and self._reveal_t < self._reveal_dur:
            self._reveal_t = min(self._reveal_dur, self._reveal_t + dt)
            self.refresh()

    def render(self) -> Text:
        p = pal(self)
        t = Text(no_wrap=True, overflow="ellipsis", end="")
        if not self._lines or self._active_idx < 0 or self._active_idx >= len(self._lines):
            return t
        _, line = self._lines[self._active_idx]
        if not line:
            return t
        prefix = "♪ " if self._glyph_tick == 0 else "♫ "
        t.append(prefix, Style(color=p["muted"]))
        if self._reveal_t < self._reveal_dur:
            frac = max(0.0, min(1.0, self._reveal_t / max(0.01, self._reveal_dur)))
            typed_n = max(1, min(len(line), int(round(len(line) * frac))))
            t.append(line[:typed_n], Style(color=p["accent"], bold=True))
            if typed_n < len(line):
                t.append("▌", Style(color=p["primary"], bold=True))
            return t
        t.append(line, Style(color=p["accent"], bold=True))
        return t
