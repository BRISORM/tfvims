"""Transparent 60-FPS 2-pane ASCII TUI music player (YouTube + SoundCloud)."""

from __future__ import annotations

import asyncio
import atexit
import math
import os
import random
import signal
import threading
import time
from typing import Any, Optional

from rich.cells import cell_len
from rich.style import Style
from rich.text import Text
from textual import on, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.css.query import NoMatches
from textual.timer import Timer
from textual.widgets import ContentSwitcher, Input, Static

from .ascii import ART_MODES, SPINNER
from .cava import Cava
from .dsp import DSPState, build_af_chain
from .dsp_panel import AudioFxPanel
from .kitty_gfx import KittyGraphicsController
from .library import Library, tracks_from, tracks_to
from .lyrics import (
    LyricsResult,
    PlaybackClock,
    fetch_synced_lyrics,
    load_offset_ms,
    save_offset_ms,
)
from .lyrics_view import LyricsView, LyricTicker
from .models import Track
from .mpris import MprisServer
from .mpv import MPVController
from .paths import APP_NAME
from .resolver import resolve_url, search, thumbnail_for
from .rpc import DiscordRPC
from .screens import HelpScreen, PickScreen, PromptScreen
from .term import TerminalZoom, spawn_hd_window
from .theme import FALLBACK as SERPANTINUM
from .theme import load_dynamic as load_dynamic_theme
from .visuals import find_custom_cover, import_custom_cover, load_visual
from .widgets import (
    VIZ_MODES,
    AsciiButton,
    Cover,
    InfoPanel,
    SeekBar,
    TabBar,
    TrackBanner,
    TrackList,
    Visualizer,
    VolumeBar,
    pal,
)

TABS = [
    ("queue", "queue"),
    ("search", "search"),
    ("favs", "favs"),
    ("lists", "lists"),
    ("lyrics", "lyrics"),
    ("fx", "fx"),
]

TOOLBARS: dict[str, list[tuple[str, str]]] = {
    "queue": [("clear", "queue_clear"), ("mix", "queue_mix"), ("save as list", "queue_save")],
    "search": [("play all", "search_play_all"), ("add all", "search_add_all")],
    "favs": [("play", "favs_play"), ("add all", "favs_add")],
    "lists": [("new", "list_new"), ("import url", "list_import")],
    "playlist": [
        ("<- back", "list_back"),
        ("play", "list_play"),
        ("add all", "list_add"),
        ("rename", "list_rename"),
        ("delete", "list_delete"),
    ],
    "lyrics": [],
    "fx": [],
}

REPEAT = {0: "rep:off", 1: "rep:all", 2: "rep:one"}

CSS = """
Screen {
    background: ansi_default;
    layout: vertical;
}
Horizontal, Vertical, Static {
    background: transparent;
}
#workspace {
    height: 1fr;
    width: 1fr;
    padding: 0 1;
}
#deck {
    width: 44%;
    min-width: 53;
    max-width: 180;
    height: 1fr;
    padding: 0 2 0 0;
}
#banner {
    margin-top: 1;
}
#info {
    margin: 0 0 1 0;
}
#lyric-ticker {
    margin-bottom: 1;
}
#seek {
    margin-bottom: 1;
}
#transport {
    height: 1;
    width: 1fr;
}
#transport .gap {
    width: 1;
}
#subcontrols {
    height: 1;
    width: 1fr;
    margin-top: 1;
}
#subcontrols .spacer {
    width: 1fr;
}
#right {
    width: 1fr;
    height: 1fr;
}
#inputrow {
    height: 1;
    margin-bottom: 0;
}
#prompt {
    width: 3;
    color: $accent;
    text-style: bold;
}
#query {
    border: none;
    height: 1;
    padding: 0 1;
    width: 1fr;
    background: transparent;
}
#query:focus {
    background: $surface 45%;
}
#body {
    height: 1fr;
    border: ascii $secondary;
    border-title-color: $accent;
    border-title-align: right;
    background: transparent;
}
#switcher {
    height: 1fr;
    width: 1fr;
    background: transparent;
}
#pane-list {
    height: 1fr;
    width: 1fr;
    background: transparent;
}
#tabrow {
    height: 1;
}
#tabrow .spacer {
    width: 1fr;
}
#toolbar {
    width: auto;
    height: 1;
}
#colhead {
    height: 1;
}
#viz {
    height: 24%;
    min-height: 6;
    max-height: 26;
}
#status {
    height: 1;
    padding: 0 1;
}

Screen.-micro #banner {
    height: 10;
}
Screen.-short #banner {
    height: 3;
}
Screen.-narrow #workspace {
    layout: vertical;
}
Screen.-narrow #deck {
    width: 100%;
    max-width: 100%;
    height: auto;
    padding: 0 0 1 0;
}
Screen.-narrow #cover {
    display: none;
}
Screen.-narrow #banner {
    height: 3;
    margin-top: 0;
}
Screen.-narrow #viz {
    height: 5;
}
Screen.-compact #banner {
    display: none;
}
Screen.-compact #viz {
    display: none;
}
Screen.-compact #inputrow .zoom-btn {
    display: none;
}
Screen.-kitty-ui #cover {
    border: round $primary;
}
Screen.-kitty-ui #body, Screen.-kitty-ui #viz {
    border: round $secondary;
}
"""


class MusicApp(App):
    TITLE = APP_NAME
    CSS = CSS
    ENABLE_COMMAND_PALETTE = False

    BINDINGS = [
        Binding("space", "toggle_pause", "play/pause"),
        Binding("n", "next_track", "next"),
        Binding("p", "prev_track", "prev"),
        Binding("right", "seek_fwd", "+5s"),
        Binding("left", "seek_back", "-5s"),
        Binding("plus,equals_sign,right_square_bracket", "vol(5)", "vol+"),
        Binding("minus,left_square_bracket", "vol(-5)", "vol-"),
        Binding("s", "toggle_shuffle", "shuffle"),
        Binding("r", "cycle_repeat", "repeat"),
        Binding("m", "cycle_viz", "viz"),
        Binding("v", "cycle_art", "art"),
        Binding("z", "zoom_out", "zoom-"),
        Binding("Z", "zoom_in", "zoom+"),
        Binding("f", "fav_current", "fav"),
        Binding("1", "tab('queue')", show=False),
        Binding("2", "tab('search')", show=False),
        Binding("3", "tab('favs')", show=False),
        Binding("4", "tab('lists')", show=False),
        Binding("5", "tab('lyrics')", show=False),
        Binding("6", "tab('fx')", show=False),
        Binding("tab", "next_tab", show=False),
        Binding("c", "toggle_custom_cover", "custom cover"),
        Binding("g", "import_custom_cover", "import cover"),
        Binding("F", "toggle_fps", "24/60 fps"),
        Binding("x", "toggle_dsp_bypass", "dsp bypass"),
        Binding("comma", "nudge_lyrics(-100)", show=False),
        Binding("full_stop", "nudge_lyrics(100)", show=False),
        Binding("slash", "focus_input", "search"),
        Binding("escape", "focus_list", show=False),
        Binding("backspace", "list_back", show=False),
        Binding("question_mark", "help", "help"),
        Binding("q", "quit", "quit"),
    ]

    def __init__(
        self,
        client_id: Optional[str] = None,
        ytdl_path: Optional[str] = None,
        theme: str = "serpantinum",
        viz: bool = True,
        cover: bool = True,
        mpris: bool = True,
        art_mode: Optional[str] = None,
        viz_mode: Optional[str] = None,
        zoom: Optional[TerminalZoom] = None,
        raw_args: Optional[list[str]] = None,
        fps_override: Optional[int] = None,
        custom_cover_path: Optional[str] = None,
        kitty_ui: bool = False,
    ) -> None:
        super().__init__(ansi_color=True)
        self.kitty_ui: bool = bool(kitty_ui)
        self.kitty_gfx: Optional[KittyGraphicsController] = (
            KittyGraphicsController() if (self.kitty_ui and KittyGraphicsController.is_supported()) else None
        )

        self._theme_path: Optional[str] = None
        self._theme_mtime: Optional[float] = None
        self.register_theme(SERPANTINUM)
        if theme == "serpantinum":
            dynamic = load_dynamic_theme()
            if dynamic is not None:
                dyn_theme, self._theme_path = dynamic
                self.register_theme(dyn_theme)
                try:
                    self._theme_mtime = os.path.getmtime(self._theme_path)
                except OSError:
                    pass
        self.theme = theme

        self.library = Library()
        st = self.library.load_state()

        saved_art = art_mode or st.get("art_mode", "ascii")
        self.art_mode: str = saved_art if saved_art in ART_MODES else "ascii"
        saved_viz = viz_mode or st.get("viz_mode", "bars")
        self.viz_mode: str = saved_viz if saved_viz in VIZ_MODES else "bars"
        saved_fps = fps_override if fps_override in (24, 60) else int(st.get("fps", 60))
        self.fps: int = 24 if saved_fps == 24 else 60
        self.custom_cover_enabled: bool = bool(st.get("custom_cover_enabled", False))
        self._custom_cover_cli_path: Optional[str] = custom_cover_path
        self._cover_gen: int = 0

        self.dsp: DSPState = DSPState.from_dict(st.get("dsp"))
        self._dsp_af_timer: Optional[Timer] = None
        self._rpc_speed_timer: Optional[Timer] = None
        self._last_af_chain: str = ""

        self.allow_yt_auto: bool = bool(st.get("allow_yt_auto", True))
        self.clock = PlaybackClock()
        self._lyrics_result: Optional[LyricsResult] = None
        self._lyrics_offset_ms: int = 0
        self._lyrics_gen: int = 0
        self._lyrics_debounce_timer: Optional[Timer] = None

        self.zoom = zoom or TerminalZoom(None)
        self._raw_args = list(raw_args or [])

        # Playback state
        self.queue: list[Track] = tracks_from(st.get("queue", []))
        self.index = -1
        self.current: Optional[Track] = None
        self.pos: Optional[float] = None
        self.dur: Optional[float] = None
        self.paused = True
        self._mpv_paused = False
        self.buffering = False
        self._last_time_pos = 0.0
        self.volume = int(st.get("volume", 80))
        self.shuffle = bool(st.get("shuffle", False))
        self.repeat = int(st.get("repeat", 0)) % 3
        self.source = st.get("source", "youtube")
        self.history: list[int] = []
        self._rpc_dirty = False

        # UI state
        self.results: list[Track] = []
        self.view = "queue"
        self._cursors: dict[str, int] = {}
        self._busy: Optional[str] = None
        self._msg = ""
        self._msg_until = 0.0
        self._msg_error = False
        self._msg_started: float = 0.0
        self._msg_typing: bool = False
        self._tick_n = 0
        self._confirm: Optional[tuple[str, float]] = None
        self._toolbar_mode: Optional[str] = None
        self._viz_on = viz
        self._cover_on = cover
        self._last_info: Any = None
        self._frame_timer: Optional[Timer] = None
        self._state_save_timer: Optional[Timer] = None
        self._last_frame_mono: float = time.monotonic()

        self.rpc = DiscordRPC(client_id)
        self.mpris = MprisServer(self, enabled=mpris)
        self.mpv = MPVController(
            ytdl_path=ytdl_path,
            on_property=self._on_property,
            on_event=self._on_mpv_event,
            volume=self.volume,
        )
        self.cava = Cava(bars=128, framerate=self.fps) if viz else None

    @property
    def speed(self) -> float:
        return self.dsp.speed

    def set_playback_speed(self, val: float) -> None:
        clamped = round(max(0.5, min(2.0, float(val))), 2)
        if abs(clamped - self.dsp.speed) < 1e-4:
            return
        self.dsp.speed = clamped
        self.dsp.preset = "custom"
        try:
            self._q("#pane-fx", AudioFxPanel).set_state(self.dsp)
        except Exception:  # noqa: BLE001
            pass
        self.mpv.set_speed(self.dsp.speed)
        self.clock.sync(self.pos or 0.0, self.speed, self.paused, self.buffering)
        self.mpris.sync()
        self._schedule_rpc_speed_update()
        self._render_status()
        self._schedule_state_save()

    # -- layout ---------------------------------------------------------------

    def compose(self) -> ComposeResult:
        with Horizontal(id="workspace"):
            with Vertical(id="deck"):
                yield Cover(id="cover")
                yield TrackBanner(id="banner")
                yield InfoPanel(id="info")
                yield LyricTicker(id="lyric-ticker")
                yield SeekBar(id="seek")
                with Horizontal(id="transport"):
                    yield AsciiButton("|<", "prev_track", tooltip="previous (p)")
                    yield AsciiButton("<<", "seek_back", tooltip="-5s (left)")
                    yield AsciiButton(" > ", "toggle_pause", id="b_play", tooltip="play/pause (space)")
                    yield AsciiButton(">>", "seek_fwd", tooltip="+5s (right)")
                    yield AsciiButton(">|", "next_track", tooltip="next (n)")
                    yield Static(classes="gap")
                    yield AsciiButton("shuf", "toggle_shuffle", id="b_shuf", tooltip="shuffle (s)")
                    yield AsciiButton(REPEAT[0], "cycle_repeat", id="b_rep", tooltip="repeat (r)")
                    yield AsciiButton("*", "fav_current", id="b_fav", tooltip="favorite (f)")
                    yield AsciiButton("L", "pl_current", tooltip="add to playlist")
                with Horizontal(id="subcontrols"):
                    yield VolumeBar(id="vol")
                    yield Static(classes="spacer")
                    yield AsciiButton(f"art:{self.art_mode}", "cycle_art", id="b_art", tooltip="cover mode (v)")
                    yield AsciiButton(f"viz:{self.viz_mode}", "cycle_viz", id="b_viz", tooltip="spectrum mode (m)")
            with Vertical(id="right"):
                with Horizontal(id="inputrow"):
                    yield AsciiButton("yt", "toggle_source", id="b_src", tooltip="youtube / soundcloud (Tab)")
                    yield Static(" >", id="prompt")
                    yield Input(placeholder="search or paste youtube / soundcloud url...", id="query")
                    yield AsciiButton("go", "submit_query")
                    yield AsciiButton("z-", "zoom_out", classes="zoom-btn", tooltip="smaller font (z)")
                    yield AsciiButton("z+", "zoom_in", classes="zoom-btn", tooltip="larger font (Z)")
                    yield AsciiButton("?", "help")
                with Vertical(id="body"):
                    with Horizontal(id="tabrow"):
                        yield TabBar(TABS, id="tabs")
                        yield Static(classes="spacer")
                        yield Horizontal(id="toolbar")
                    with ContentSwitcher(id="switcher", initial="pane-list"):
                        with Vertical(id="pane-list"):
                            yield Static(id="colhead")
                            yield TrackList(id="tl")
                        yield LyricsView(allow_yt_auto=self.allow_yt_auto, id="pane-lyrics")
                        yield AudioFxPanel(state=self.dsp, id="pane-fx")
                yield Visualizer(mode=self.viz_mode, id="viz")
        yield Static(id="status")

    def _q(self, selector: str, expect_type: Any = None) -> Any:
        root = self.screen_stack[0] if self.screen_stack else self.screen
        return root.query_one(selector, expect_type) if expect_type else root.query_one(selector)

    @property
    def tl(self) -> TrackList:
        return self._q("#tl", TrackList)

    async def on_mount(self) -> None:
        self._q("#vol", VolumeBar).set_value(self.volume)
        self._q("#b_src", AsciiButton).set(label="yt" if self.source == "youtube" else "sc")
        self._q("#lyric-ticker", LyricTicker).display = False
        self._sync_fx_buttons()
        if not self._cover_on:
            self._q("#cover").display = False
        if not self._viz_on:
            self._q("#viz").display = False
        if self._custom_cover_cli_path:
            try:
                import_custom_cover(self._custom_cover_cli_path)
                self.custom_cover_enabled = True
            except ValueError as exc:
                self.notify_status(f"custom cover error: {exc}", error=True)
        if self._cover_on and self.custom_cover_enabled:
            cpath = find_custom_cover()
            if cpath:
                self._start_custom_cover_load(cpath)
            else:
                self.custom_cover_enabled = False
        self.mpv.set_speed(self.dsp.speed)
        self.mpv.set_pitch_correction(self.dsp.pitch_lock)
        self.mpv.set_loop_file(self.repeat == 2)
        init_af = build_af_chain(self.dsp)
        self._last_af_chain = init_af
        if init_af:
            self._apply_af_worker(init_af)
        self._apply_size_classes()
        self._refresh_view()
        self.tl.focus()
        if self._viz_on and self.cava is not None and not self.cava.start():
            self.cava = None
        await self.mpris.start()
        self._last_frame_mono = time.monotonic()
        self._frame_timer = self.set_interval(1.0 / self.fps, self._frame_tick)
        self.set_interval(0.20, self._ui_tick)
        self._install_signal_handlers()
        atexit.register(self._save_session)
        if self.rpc.enabled:
            self.notify_status("discord rpc: connecting in background")
        elif self.rpc.last_error:
            self.notify_status(f"discord rpc off ({self.rpc.last_error})")

    def _install_signal_handlers(self) -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return

        def _on_term() -> None:
            self._save_session()
            self.exit()

        for sig in (signal.SIGTERM, signal.SIGHUP):
            try:
                loop.add_signal_handler(sig, _on_term)
            except (NotImplementedError, RuntimeError, ValueError):
                pass

    def _schedule_state_save(self) -> None:
        if not self.is_running:
            return
        try:
            if self._state_save_timer is not None:
                self._state_save_timer.stop()
            self._state_save_timer = self.set_timer(0.8, self._flush_scheduled_state)
        except Exception:  # noqa: BLE001
            self._save_session()

    def _flush_scheduled_state(self) -> None:
        self._state_save_timer = None
        self._save_session()

    def _save_session(self) -> None:
        self.library.save_state(
            {
                "queue": tracks_to(self.queue),
                "volume": self.volume,
                "shuffle": self.shuffle,
                "repeat": self.repeat,
                "source": self.source,
                "art_mode": self.art_mode,
                "viz_mode": self.viz_mode,
                "fps": self.fps,
                "custom_cover_enabled": self.custom_cover_enabled,
                "dsp": self.dsp.to_dict(),
                "allow_yt_auto": self.allow_yt_auto,
            }
        )

    def on_unmount(self) -> None:
        if self.kitty_gfx is not None:
            self.kitty_gfx.clear(force=True)
        self._save_session()
        if self.cava:
            self.cava.stop()
        self.mpris.close()
        self.rpc.close()
        self.mpv.quit()
        self.zoom.restore()

    def push_screen(
        self,
        screen: Any,
        callback: Any = None,
        wait_for_dismiss: bool = False,
        *,
        mode: Optional[str] = None,
    ) -> Any:
        if self.kitty_gfx is not None:
            self.kitty_gfx.clear()

        def _after_modal(res: Any = None) -> None:
            try:
                if self._cover_on:
                    self._q("#cover", Cover).invalidate()
            except Exception:  # noqa: BLE001
                pass
            if callback is not None:
                callback(res)

        if wait_for_dismiss:
            return super().push_screen(screen, callback, wait_for_dismiss=True, mode=mode)
        return super().push_screen(screen, _after_modal, wait_for_dismiss=False, mode=mode)

    def on_art_resolved(self) -> None:
        """Called when a track's thumbnail URL finishes resolving asynchronously."""
        self._rpc_dirty = True
        self.mpris.sync()

    def _on_layout_change(self) -> None:
        self._apply_size_classes()

    def _apply_size_classes(self) -> None:
        w, h = self.size
        if not w or not h:
            return
        for sc in self.screen_stack:
            sc.set_class(h >= 68 and w >= 160, "-micro")
            sc.set_class(h < 33, "-short")
            sc.set_class(w < 112, "-narrow")
            sc.set_class(h < 25, "-compact")
            sc.set_class(self.kitty_ui, "-kitty-ui")
        if self.kitty_gfx is not None and w < 112:
            try:
                self._q("#cover", Cover).clear_kitty_overlay()
            except Exception:  # noqa: BLE001
                pass
        self.call_after_refresh(self._update_colhead)

    # -- FX & zoom actions ----------------------------------------------------

    def _sync_fx_buttons(self) -> None:
        self._q("#b_viz", AsciiButton).set(label=f"viz:{self.viz_mode}", active=True)
        self._q("#b_art", AsciiButton).set(label=f"art:{self.art_mode}", active=True)

    def action_cycle_viz(self) -> None:
        idx = (VIZ_MODES.index(self.viz_mode) + 1) % len(VIZ_MODES)
        self.viz_mode = VIZ_MODES[idx]
        self._q("#viz", Visualizer).set_mode(self.viz_mode)
        self._sync_fx_buttons()
        self._schedule_state_save()
        self.notify_status(f"spectrum: {self.viz_mode}")

    def action_cycle_art(self) -> None:
        idx = (ART_MODES.index(self.art_mode) + 1) % len(ART_MODES)
        self.art_mode = ART_MODES[idx]
        self._sync_fx_buttons()
        self._q("#cover", Cover).invalidate()
        self._schedule_state_save()
        self.notify_status(f"cover: {self.art_mode}")

    def action_zoom_out(self) -> None:
        if self.zoom.step(-1.0):
            pt = f"{self.zoom.current_pt:.1f}pt" if self.zoom.current_pt else "smaller"
            self.notify_status(f"font -> {pt}")
            return
        if os.environ.get("TFVIMS_HD_WIN") != "1" and os.environ.get("MUSIC_PLAYER_HD_WIN") != "1":
            if self._confirm_twice("hdwin", "reopen in 6.0pt micro-ASCII window"):
                self._save_session()
                if spawn_hd_window(self._raw_args, font_size=6.0):
                    self.exit()
                    return
        self.notify_status("open a new kitty window so allow_remote_control applies", error=True)

    def action_zoom_in(self) -> None:
        if self.zoom.step(1.0):
            pt = f"{self.zoom.current_pt:.1f}pt" if self.zoom.current_pt else "larger"
            self.notify_status(f"font -> {pt}")
        else:
            self.notify_status("use Ctrl+Shift++ in kitty", error=True)

    # -- status line ----------------------------------------------------------

    def notify_status(self, msg: str, error: bool = False, secs: float = 4.5) -> None:
        self._msg = msg
        self._msg_error = error
        self._msg_until = time.time() + secs
        self._msg_started = time.monotonic()
        self._msg_typing = bool(msg)
        self._render_status()

    def _set_busy(self, msg: Optional[str]) -> None:
        self._busy = msg
        self._render_status()

    def _render_status(self) -> None:
        try:
            status = self._q("#status", Static)
        except Exception:  # noqa: BLE001
            return
        p = pal(status)
        w = max(10, status.content_size.width or (self.size.width - 2))
        left = Text(no_wrap=True, overflow="ellipsis", end="")
        if self._busy:
            left.append(f"{SPINNER[self._tick_n % 4]} ", Style(color=p["accent"], bold=True))
            left.append(self._busy, Style(color=p["fg"]))
        elif self._msg and time.time() < self._msg_until:
            left.append(":: ", Style(color=p["error"] if self._msg_error else p["accent"], bold=True))
            shown_n = int(max(0.0, time.monotonic() - self._msg_started) * 65.0) + 1
            if shown_n < len(self._msg):
                left.append(self._msg[:shown_n], Style(color=p["error"] if self._msg_error else p["fg"]))
                left.append("▌", Style(color=p["accent"], bold=True))
            else:
                self._msg_typing = False
                left.append(self._msg, Style(color=p["error"] if self._msg_error else p["fg"]))
        else:
            self._msg_typing = False
            left.append(":: ", Style(color=p["dim"]))
            left.append("? help  / search  space play  v cover  m viz  1-6 tabs", Style(color=p["dim"]))
        right = Text(no_wrap=True, end="")
        if self.kitty_ui:
            right.append("ui:", Style(color=p["muted"]))
            right.append("kitty  ", Style(color=p["accent"]))
        dsp_lbl = self.dsp.status_label()
        if dsp_lbl != "flat":
            right.append("dsp:", Style(color=p["muted"]))
            right.append(dsp_lbl, Style(color=p["muted"] if self.dsp.bypass else p["accent"]))
            right.append("  ")
        if self.mpris.active:
            right.append("mpris  ", Style(color=p["accent"]))
        if self.rpc.enabled:
            right.append("rpc:", Style(color=p["muted"]))
            right.append("on" if self.rpc.connected else "wait", Style(color=p["accent"] if self.rpc.connected else p["muted"]))
            right.append("  ")
        right.append("viz:", Style(color=p["muted"]))
        right.append(
            f"{self.viz_mode}/{self.fps}fps" if (self.cava and self.cava.alive) else (f"sim/{self.fps}fps" if self._viz_on else "off"),
            Style(color=p["accent"] if self._viz_on else p["muted"]),
        )
        space = w - cell_len(right.plain)
        left.truncate(max(1, space - 1), overflow="ellipsis", pad=True)
        status.update(left + right)

    # -- views ----------------------------------------------------------------

    def _view_mode(self) -> str:
        return "playlist" if self.view.startswith("pl:") else self.view

    def _playing_in(self, items: list[Track]) -> int:
        if self.current is None:
            return -1
        url = self.current.webpage_url
        for i, t in enumerate(items):
            if t.webpage_url == url:
                return i
        return -1

    def _view_items(self) -> tuple[str, list[Any], int]:
        mode = self._view_mode()
        if mode == "queue":
            return mode, self.queue, self.index
        if mode == "search":
            return mode, self.results, self._playing_in(self.results)
        if mode == "favs":
            return mode, self.library.favorites, self._playing_in(self.library.favorites)
        if mode == "lists":
            rows = [(n, len(ts), sum(t.duration for t in ts)) for n, ts in self.library.playlists.items()]
            return mode, rows, -1
        if mode in ("lyrics", "fx"):
            return mode, [], -1
        name = self.view[3:]
        items = self.library.playlists.get(name, [])
        return mode, items, self._playing_in(items)

    def _refresh_view(self) -> None:
        mode, items, playing = self._view_items()
        is_list = mode not in ("lyrics", "fx")
        if is_list:
            self.tl.set_items(items, mode, playing)
        tabs = self._q("#tabs", TabBar)
        tabs.update_state(
            "lists" if mode == "playlist" else mode,
            {
                "queue": len(self.queue),
                "search": len(self.results),
                "favs": len(self.library.favorites),
                "lists": len(self.library.playlists),
            },
        )
        body = self._q("#body")
        body.border_title = f" list: {self.view[3:]} " if mode == "playlist" else f" {mode} "
        if self._toolbar_mode != mode:
            self._toolbar_mode = mode
            bar = self._q("#toolbar", Horizontal)
            bar.remove_children()
            bar.mount_all([AsciiButton(label, action) for label, action in TOOLBARS.get(mode, [])])
        try:
            self._q("#colhead", Static).display = is_list
        except Exception:  # noqa: BLE001
            pass
        if is_list:
            self._update_colhead()

    def _update_colhead(self) -> None:
        if self._view_mode() in ("lyrics", "fx"):
            return
        try:
            tl = self.tl
            self._q("#colhead", Static).update(tl.header_text(tl.scrollable_content_region.width or 40))
        except Exception:  # noqa: BLE001
            pass

    def switch_view(self, view: str) -> None:
        if self.view not in ("lyrics", "fx"):
            self._cursors[self.view] = self.tl.cursor
        self.view = view
        switcher = self._q("#switcher", ContentSwitcher)
        if view == "lyrics":
            switcher.current = "pane-lyrics"
        elif view == "fx":
            switcher.current = "pane-fx"
        else:
            switcher.current = "pane-list"
            self.tl.cursor = self._cursors.get(view, 0)
            self.tl.scroll_to(y=0, animate=False)
        self._refresh_view()

    def action_tab(self, key: str) -> None:
        self.switch_view(key)
        if key == "lyrics":
            try:
                self._q("#lyrics-scroll").focus()
            except Exception:  # noqa: BLE001
                pass
        elif key == "fx":
            try:
                self._q("#fx-eq-0").focus()
            except Exception:  # noqa: BLE001
                pass
        else:
            self.tl.focus()

    def action_next_tab(self) -> None:
        cur = "lists" if self.view.startswith("pl:") else self.view
        keys = [k for k, _ in TABS]
        idx = (keys.index(cur) + 1) % len(keys) if cur in keys else 0
        self.action_tab(keys[idx])

    @on(TabBar.Selected)
    def _tab_clicked(self, event: TabBar.Selected) -> None:
        self.action_tab(event.key)

    # -- playback core --------------------------------------------------------

    def play_index(self, i: int, record: bool = True) -> None:
        if not (0 <= i < len(self.queue)):
            return
        if record and self.index >= 0 and self.index != i:
            self.history.append(self.index)
            del self.history[:-200]
        track = self.queue[i]
        if not track.thumbnail and "youtu" in track.webpage_url.lower():
            track.thumbnail = thumbnail_for(track) or ""
        self.index = i
        self.current = track
        self.pos = 0.0
        self._last_time_pos = 0.0
        self.dur = track.duration or None
        self.paused = False
        self._mpv_paused = False
        self.buffering = True
        self.mpv.set_loop_file(self.repeat == 2)
        self.mpv.play(track.webpage_url)
        self.clock.sync(0.0, self.speed, False, True)
        self._schedule_lyrics_fetch(track)
        if self._cover_on:
            if self.custom_cover_enabled and find_custom_cover():
                if not track.thumbnail:
                    self._resolve_thumb_only(track)
            else:
                self._q("#cover", Cover).show(track)
        elif not track.thumbnail:
            self._resolve_thumb_only(track)
        self._q("#banner", TrackBanner).step(True, 1.0 / self.fps)
        self._rpc_dirty = True
        self.mpris.sync()
        self._refresh_view()
        self._schedule_state_save()
        self.notify_status(f"playing: {track.label}")

    @work(thread=True, exclusive=True, group="thumb-mpris")
    def _resolve_thumb_only(self, track: Track) -> None:
        url = thumbnail_for(track)
        if url and not track.thumbnail:
            track.thumbnail = url
            self.call_from_thread(self.on_art_resolved)

    def play_list(self, tracks: list[Track], start: int = 0) -> None:
        if not tracks:
            return
        self.queue = list(tracks)
        self.history.clear()
        self.index = -1
        self.play_index(max(0, min(start, len(tracks) - 1)), record=False)

    def play_now(self, track: Track) -> None:
        pos = self.index + 1 if self.index >= 0 else len(self.queue)
        self.queue.insert(pos, track)
        self.history.clear()
        self.play_index(pos)

    def enqueue(self, tracks: list[Track]) -> None:
        if not tracks:
            return
        self.queue.extend(tracks)
        self.notify_status(f"+{len(tracks)} to queue" if len(tracks) > 1 else f"queued: {tracks[0].label}")
        if self.current is None and self.index < 0:
            self.play_index(len(self.queue) - len(tracks))
        else:
            self._refresh_view()
            self._schedule_state_save()

    def _stop(self) -> None:
        self.mpv.stop()
        self.index = -1
        self.current = None
        self.pos = self.dur = None
        self.paused = True
        self.buffering = False
        self.clock.sync(0.0, self.speed, True, False)
        self._clear_lyrics()
        if self._cover_on and not (self.custom_cover_enabled and find_custom_cover()):
            self._q("#cover", Cover).show(None)
        self._q("#banner", TrackBanner).step(False, 1.0 / self.fps)
        self._rpc_dirty = True
        self.mpris.sync()
        self._refresh_view()

    def _next_index(self) -> Optional[int]:
        if not self.queue:
            return None
        if self.shuffle and len(self.queue) > 1:
            return random.choice([i for i in range(len(self.queue)) if i != self.index])
        if self.index + 1 < len(self.queue):
            return self.index + 1
        if self.repeat == 1:
            return 0
        return None

    def _auto_next(self) -> None:
        if self.repeat == 2 and self.index >= 0:
            self.play_index(self.index, record=False)
            return
        nxt = self._next_index()
        if nxt is None:
            self._stop()
            self.notify_status("end of queue")
        else:
            self.play_index(nxt)

    def state_label(self) -> tuple[str, str]:
        p = pal(self.screen)
        if self.current is None:
            return "[] stopped", p["muted"]
        if self.paused:
            return "|| paused", p["secondary"]
        if self.buffering:
            return f"{SPINNER[self._tick_n % 4]} buffering", p["accent"]
        return "> playing", p["accent"]

    # -- mpv callbacks --------------------------------------------------------

    def _on_property(self, name: str, value: Any) -> None:
        if name == "time-pos":
            if isinstance(value, (int, float)):
                pos_val = float(value)
                wrapped = self.repeat == 2 and self._last_time_pos > 2.0 and pos_val < 1.5
                self.pos = pos_val
                self._last_time_pos = pos_val
                self.buffering = False
                self.clock.sync(self.pos, self.speed, self.paused, self.buffering)
                if wrapped:
                    self._rpc_dirty = True
                    if getattr(self, "_thread_id", None) == threading.get_ident():
                        self.mpris.emit_seeked(pos_val)
                    else:
                        try:
                            self.call_from_thread(self.mpris.emit_seeked, pos_val)
                        except Exception:  # noqa: BLE001
                            pass
            else:
                self.pos = None
        elif name == "duration":
            if isinstance(value, (int, float)) and value > 0:
                self.dur = float(value)
                if self.current is not None and not self.current.duration:
                    self.current.duration = float(value)
                self._rpc_dirty = True
        elif name == "pause":
            self._mpv_paused = bool(value)
            self.paused = self._mpv_paused
            self.clock.sync(self.pos or 0.0, self.speed, self.paused, self.buffering)
            self._rpc_dirty = True
        elif name == "paused-for-cache":
            self.buffering = bool(value)
            self.clock.sync(self.pos or 0.0, self.speed, self.paused, self.buffering)
        elif name == "speed":
            if isinstance(value, (int, float)):
                self.clock.sync(self.pos or 0.0, float(value), self.paused, self.buffering)
        elif name == "media-title":
            cur = self.current
            if cur is not None and isinstance(value, str) and value and cur.title in ("", "Unknown"):
                cur.title = value

    def _on_mpv_event(self, event: str, data: dict) -> None:
        if event == "file-loaded":
            if not self.paused and self._mpv_paused:
                self.mpv.set_pause(False)
        elif event == "playback-restart":
            self.buffering = False
            self.clock.sync(self.pos or 0.0, self.speed, self.paused, False)
        elif event == "end-file":
            reason = data.get("reason")
            if reason == "eof":
                self.call_from_thread(self._auto_next)
            elif reason == "error":
                self.call_from_thread(self._play_failed, str(data.get("file_error") or "error"))

    def _play_failed(self, err: str) -> None:
        name = self.current.label if self.current else "track"
        self.notify_status(f"can't play {name}: {err}", error=True, secs=8)
        nxt = self._next_index()
        if nxt is not None and nxt != self.index:
            self.play_index(nxt)
        else:
            self._stop()

    # -- 60 FPS animation loop + 5 Hz state sync ------------------------------

    def _frame_tick(self) -> None:
        if not self.is_running or not self.screen_stack:
            return
        now = time.monotonic()
        dt = max(0.0, min(0.1, now - self._last_frame_mono))
        self._last_frame_mono = now
        playing = self.current is not None and not self.paused and not self.buffering
        try:
            banner = self._q("#banner", TrackBanner)
            if banner.display and banner.region.height:
                banner.step(playing, dt)
            self._q("#info", InfoPanel).step(dt)
            self._q("#seek", SeekBar).step(playing, dt)
            if self._cover_on:
                cov = self._q("#cover", Cover)
                if cov.display and cov.region.height:
                    cov.step(playing, dt)
            if self._viz_on:
                viz = self._q("#viz", Visualizer)
                if viz.display and viz.region.height:
                    if not playing:
                        vals: list[float] = []
                    elif self.cava is not None and self.cava.alive:
                        vals = self.cava.frame
                    else:
                        t = time.time()
                        vals = [
                            max(0.0, 0.45 + 0.34 * math.sin(t * 3.4 + i * 0.5) * math.sin(t * 1.4 + i * 0.2) + random.uniform(-0.08, 0.08))
                            * (1.0 - i / 80)
                            for i in range(48)
                        ]
                    viz.step_audio(vals, playing, dt)
            lyrics_view = self._q("#pane-lyrics", LyricsView)
            if self._lyrics_result and self._lyrics_result.lines:
                pos_now = self.clock.now(self._lyrics_offset_ms)
                lyrics_view.update_position(pos_now)
                ticker = self._q("#lyric-ticker", LyricTicker)
                if ticker.display:
                    ticker.update_position(pos_now)
                    ticker.step(dt)
            lyrics_view.step(dt)
            if self._msg_typing:
                self._render_status()
        except NoMatches:
            return

    def _ui_tick(self) -> None:
        if not self.is_running or not self.screen_stack:
            return
        try:
            self._tick_n += 1
            playing = self.current is not None and not self.paused
            dur = self.dur or (self.current.duration if self.current else 0.0) or 0.0
            self._q("#seek", SeekBar).set_pos(self.pos or 0.0, dur)
            self._q("#vol", VolumeBar).set_value(self.volume)

            info_key = (
                id(self.current),
                self.current.title if self.current else "",
                self.paused,
                self.buffering and self._tick_n,
                self.index,
                len(self.queue),
                self.library.is_fav(self.current),
            )
            if info_key != self._last_info:
                self._last_info = info_key
                self._q("#info", InfoPanel).refresh()

            self._q("#b_play", AsciiButton).set(label="||" if playing else " > ", active=playing)
            self._q("#b_shuf", AsciiButton).set(active=self.shuffle)
            self._q("#b_rep", AsciiButton).set(label=REPEAT[self.repeat], active=self.repeat > 0)
            self._q("#b_fav", AsciiButton).set(active=self.library.is_fav(self.current))
            self._render_status()
        except NoMatches:
            return

        self.mpris.sync()

        if self._rpc_dirty:
            self._rpc_dirty = False
            if self.current is None:
                self.rpc.clear()
            else:
                self.rpc.update(self.current, self.pos or 0.0, dur, self.paused, speed=self.speed)

        if self._tick_n % 10 == 0:
            self._check_theme_update()

    def _check_theme_update(self) -> None:
        if not self._theme_path:
            return
        try:
            mtime = os.path.getmtime(self._theme_path)
        except OSError:
            return
        if mtime == self._theme_mtime:
            return
        self._theme_mtime = mtime
        dynamic = load_dynamic_theme()
        if dynamic is None:
            return
        self.register_theme(dynamic[0])
        try:
            self._watch_theme(self.theme)
            self._q("#cover", Cover).invalidate()
        except Exception:  # noqa: BLE001
            pass
        for w in self.screen_stack[0].query("*"):
            w.refresh()
        self._update_colhead()

    # -- transport actions ----------------------------------------------------

    def action_toggle_pause(self) -> None:
        if self.current is None:
            if self.queue:
                self.play_index(max(0, self.tl.cursor if self.view == "queue" else 0))
            return
        self.paused = not self.paused
        self.mpv.set_pause(self.paused)
        self.clock.sync(self.pos or 0.0, self.speed, self.paused, self.buffering)
        self._rpc_dirty = True
        self._ui_tick()

    def action_next_track(self) -> None:
        if self.repeat == 2 and self.index >= 0 and not self.shuffle:
            nxt = self.index + 1 if self.index + 1 < len(self.queue) else 0
        else:
            nxt = self._next_index()
            if nxt is None and self.queue:
                nxt = 0
        if nxt is not None:
            self.play_index(nxt)

    def action_prev_track(self) -> None:
        if (self.pos or 0) > 3 or not self.queue:
            self.mpv.seek(0, absolute=True)
            self.pos = 0.0
            self.mpris.emit_seeked(0.0)
        elif self.shuffle and self.history:
            self.play_index(self.history.pop(), record=False)
        elif self.index > 0:
            self.play_index(self.index - 1, record=False)
        else:
            self.mpv.seek(0, absolute=True)
            self.pos = 0.0
            self.mpris.emit_seeked(0.0)
        self._rpc_dirty = True

    def action_seek_fwd(self) -> None:
        self.mpv.seek(5)
        self.pos = (self.pos or 0.0) + 5.0
        self.clock.sync(self.pos, self.speed, self.paused, self.buffering)
        self.mpris.emit_seeked(self.pos)
        self._rpc_dirty = True

    def action_seek_back(self) -> None:
        self.mpv.seek(-5)
        self.pos = max(0.0, (self.pos or 0.0) - 5.0)
        self.clock.sync(self.pos, self.speed, self.paused, self.buffering)
        self.mpris.emit_seeked(self.pos)
        self._rpc_dirty = True

    def action_vol(self, delta: int) -> None:
        self._set_volume(self.volume + delta)

    def _set_volume(self, v: int) -> None:
        self.volume = max(0, min(100, v))
        self.mpv.set_volume(self.volume)
        self._q("#vol", VolumeBar).set_value(self.volume)
        self.mpris.sync()
        self._schedule_state_save()

    @on(VolumeBar.Changed)
    def _vol_changed(self, event: VolumeBar.Changed) -> None:
        self._set_volume(event.value)

    @on(SeekBar.Seek)
    def _seek(self, event: SeekBar.Seek) -> None:
        dur = self.dur or (self.current.duration if self.current else 0)
        if dur:
            self.mpv.seek(event.frac * dur, absolute=True)
            self.pos = event.frac * dur
            self.clock.sync(self.pos, self.speed, self.paused, self.buffering)
            self.mpris.emit_seeked(self.pos)
            self._rpc_dirty = True

    # -- DSP, Lyrics, Custom Cover, FPS ---------------------------------------

    def _schedule_rpc_speed_update(self) -> None:
        if self._rpc_speed_timer is not None:
            self._rpc_speed_timer.stop()
        self._rpc_speed_timer = self.set_timer(1.5, self._mark_rpc_dirty)

    def _mark_rpc_dirty(self) -> None:
        self._rpc_speed_timer = None
        self._rpc_dirty = True

    @on(AudioFxPanel.Changed)
    def _on_dsp_changed(self, event: AudioFxPanel.Changed) -> None:
        self._apply_dsp(event.state)

    def _apply_dsp(self, new_state: DSPState) -> None:
        prev_speed = self.dsp.speed
        prev_pitch = self.dsp.pitch_lock
        self.dsp = new_state.copy()
        if abs(self.dsp.speed - prev_speed) > 1e-4:
            self.mpv.set_speed(self.dsp.speed)
            self.clock.sync(self.pos or 0.0, self.speed, self.paused, self.buffering)
            self.mpris.sync()
            self._schedule_rpc_speed_update()
        if self.dsp.pitch_lock != prev_pitch:
            self.mpv.set_pitch_correction(self.dsp.pitch_lock)
        if self._dsp_af_timer is not None:
            self._dsp_af_timer.stop()
        chain = build_af_chain(self.dsp)
        if chain != self._last_af_chain:
            self._dsp_af_timer = self.set_timer(0.15, lambda: self._apply_af_worker(chain))
        self._render_status()
        self._schedule_state_save()

    @work(thread=True, exclusive=True, group="dsp-af")
    def _apply_af_worker(self, chain: str) -> None:
        self._last_af_chain = chain
        res = self.mpv.set_af(chain)
        err = res.get("error") if isinstance(res, dict) else None
        if err not in (None, "success"):
            self.call_from_thread(self.notify_status, f"dsp error: {err}", True)

    def action_toggle_dsp_bypass(self) -> None:
        self.dsp.bypass = not self.dsp.bypass
        try:
            self._q("#pane-fx", AudioFxPanel).set_state(self.dsp)
        except Exception:  # noqa: BLE001
            pass
        self._apply_dsp(self.dsp)
        self.notify_status(f"dsp: {self.dsp.status_label()}")

    def _clear_lyrics(self) -> None:
        self._lyrics_gen += 1
        if self._lyrics_debounce_timer is not None:
            self._lyrics_debounce_timer.stop()
            self._lyrics_debounce_timer = None
        self._lyrics_result = None
        self._lyrics_offset_ms = 0
        try:
            self._q("#pane-lyrics", LyricsView).set_lyrics(None, 0)
            ticker = self._q("#lyric-ticker", LyricTicker)
            ticker.clear()
            ticker.display = False
        except Exception:  # noqa: BLE001
            pass

    def _schedule_lyrics_fetch(self, track: Track) -> None:
        self._lyrics_gen += 1
        gen = self._lyrics_gen
        if self._lyrics_debounce_timer is not None:
            self._lyrics_debounce_timer.stop()
        self._lyrics_result = None
        self._lyrics_offset_ms = load_offset_ms(track.webpage_url)
        try:
            self._q("#pane-lyrics", LyricsView).set_loading("loading...")
            ticker = self._q("#lyric-ticker", LyricTicker)
            ticker.clear()
            ticker.display = False
        except Exception:  # noqa: BLE001
            pass
        self._lyrics_debounce_timer = self.set_timer(0.3, lambda: self._fetch_lyrics_worker(track, gen))

    @work(thread=True, exclusive=True, group="lyrics-fetch")
    def _fetch_lyrics_worker(self, track: Track, gen: int) -> None:
        if gen != self._lyrics_gen:
            return
        dur = track.duration or self.dur or 0.0
        res = fetch_synced_lyrics(
            track.webpage_url,
            track.title,
            track.artist,
            dur,
            track.source,
            allow_yt_auto=self.allow_yt_auto,
        )
        self.call_from_thread(self._on_lyrics_loaded, gen, track.webpage_url, res)

    def _on_lyrics_loaded(self, gen: int, url: str, res: LyricsResult) -> None:
        if gen != self._lyrics_gen:
            return
        self._lyrics_result = res
        offset_ms = load_offset_ms(url)
        self._lyrics_offset_ms = offset_ms
        try:
            self._q("#pane-lyrics", LyricsView).set_lyrics(res, offset_ms)
            ticker = self._q("#lyric-ticker", LyricTicker)
            if res.lines:
                ticker.set_lyrics(res.lines)
                ticker.display = True
                ticker.update_position(self.clock.now(offset_ms))
            else:
                ticker.clear()
                ticker.display = False
        except Exception:  # noqa: BLE001
            pass

    @on(LyricsView.SeekTo)
    def _on_lyrics_seek(self, event: LyricsView.SeekTo) -> None:
        if self.current is None:
            return
        self.mpv.seek(event.seconds, absolute=True)
        self.pos = event.seconds
        self.clock.sync(self.pos, self.speed, self.paused, self.buffering)
        self.mpris.emit_seeked(self.pos)
        self._rpc_dirty = True

    @on(LyricsView.OffsetChanged)
    def _on_lyrics_offset(self, event: LyricsView.OffsetChanged) -> None:
        self._lyrics_offset_ms = event.offset_ms
        if self.current is not None:
            save_offset_ms(self.current.webpage_url, event.offset_ms)
        self.notify_status(f"lyrics offset: {event.offset_ms:+d}ms")

    @on(LyricsView.ToggleYtAuto)
    def _on_lyrics_toggle_yt_auto(self, event: LyricsView.ToggleYtAuto) -> None:
        self.allow_yt_auto = event.enabled
        self._schedule_state_save()
        self.notify_status(f"yt auto-captions: {'on' if event.enabled else 'off'}")
        if self.current is not None:
            self._schedule_lyrics_fetch(self.current)

    def action_nudge_lyrics(self, delta_ms: int) -> None:
        try:
            self._q("#pane-lyrics", LyricsView).nudge_offset(delta_ms)
        except Exception:  # noqa: BLE001
            pass

    def _start_custom_cover_load(self, path: str) -> None:
        self._cover_gen += 1
        self._load_custom_cover_worker(path, self._cover_gen)

    @work(thread=True, exclusive=True, group="cover-raster")
    def _load_custom_cover_worker(self, path: str, gen: int) -> None:
        try:
            asset = load_visual(path)
        except Exception as exc:  # noqa: BLE001
            self.call_from_thread(self.notify_status, f"custom cover error: {exc}", True)
            return
        self.call_from_thread(self._on_custom_cover_loaded, asset, gen)

    def _on_custom_cover_loaded(self, asset: Any, gen: int) -> None:
        if gen != self._cover_gen or not self.custom_cover_enabled:
            return
        try:
            self._q("#cover", Cover).set_visual_asset(asset)
        except Exception:  # noqa: BLE001
            pass

    def action_toggle_custom_cover(self) -> None:
        if self.custom_cover_enabled:
            self.custom_cover_enabled = False
            self._cover_gen += 1
            cov = self._q("#cover", Cover)
            cov.set_visual_asset(None)
            cov.show(self.current)
            self._schedule_state_save()
            self.notify_status("custom cover: off")
            return
        path = find_custom_cover()
        if not path:
            self.notify_status("no custom cover imported (press g)", error=True)
            return
        self.custom_cover_enabled = True
        self._start_custom_cover_load(path)
        self._schedule_state_save()
        self.notify_status("custom cover: on")

    def action_import_custom_cover(self) -> None:
        def done(path: Optional[str]) -> None:
            if not path:
                return
            try:
                imported = import_custom_cover(path)
            except ValueError as exc:
                self.notify_status(f"custom cover error: {exc}", error=True)
                return
            self.custom_cover_enabled = True
            self._start_custom_cover_load(imported)
            self.notify_status("custom cover imported")

        self.push_screen(PromptScreen("import custom cover (.gif/.webp/.png/.jpg)", "~/cover.gif"), done)

    def action_toggle_fps(self) -> None:
        self.fps = 24 if self.fps == 60 else 60
        if self._frame_timer is not None:
            self._frame_timer.stop()
        self._last_frame_mono = time.monotonic()
        self._frame_timer = self.set_interval(1.0 / self.fps, self._frame_tick)
        if self._viz_on:
            if self.cava is not None:
                self.cava.stop()
            self.cava = Cava(bars=128, framerate=self.fps)
            if not self.cava.start():
                self.cava = None
        self.notify_status(f"fps: {self.fps}")
        self._render_status()
        self._schedule_state_save()

    def action_toggle_shuffle(self) -> None:
        self.shuffle = not self.shuffle
        self.notify_status(f"shuffle {'on' if self.shuffle else 'off'}")
        self._ui_tick()
        self._schedule_state_save()

    def set_repeat(self, mode: int) -> None:
        self.repeat = int(mode) % 3
        self.mpv.set_loop_file(self.repeat == 2)
        self._ui_tick()
        self._schedule_state_save()

    def action_cycle_repeat(self) -> None:
        nxt = (self.repeat + 1) % 3
        self.set_repeat(nxt)
        self.notify_status(REPEAT[self.repeat].replace("rep:", "repeat: "))

    def action_fav_current(self) -> None:
        if self.current is None:
            self.notify_status("nothing playing")
            return
        self._toggle_fav(self.current)

    def action_pl_current(self) -> None:
        if self.current is None:
            self.notify_status("nothing playing")
            return
        self._pick_playlist([self.current])

    def _toggle_fav(self, track: Track) -> None:
        on_ = self.library.toggle_fav(track)
        self.notify_status(f"{'*' if on_ else 'x'} {'added to' if on_ else 'removed from'} favs: {track.title}")
        self._refresh_view()
        self._last_info = None

    def _pick_playlist(self, tracks: list[Track]) -> None:
        def done(name: Optional[str]) -> None:
            if not name:
                return
            if name.startswith("\x00"):
                name = self.library.create(name[1:])
            added = self.library.add_to(name, tracks)
            self.notify_status(f"+{added} to '{name}'" + ("" if added == len(tracks) else f" ({len(tracks) - added} already there)"))
            self._refresh_view()

        what = tracks[0].title if len(tracks) == 1 else f"{len(tracks)} tracks"
        self.push_screen(PickScreen(f"add {what[:40]} to playlist", list(self.library.playlists)), done)

    def _confirm_twice(self, key: str, what: str) -> bool:
        now = time.time()
        if self._confirm and self._confirm[0] == key and now < self._confirm[1]:
            self._confirm = None
            return True
        self._confirm = (key, now + 3.5)
        self.notify_status(f"press/click again to {what}", error=True, secs=3.5)
        return False

    # -- list interactions ----------------------------------------------------

    @on(TrackList.Activated)
    def _list_action(self, event: TrackList.Activated) -> None:
        mode, items, _ = self._view_items()
        i, act = event.index, event.action
        if not (0 <= i < len(items)):
            return
        item = items[i]

        if mode == "lists":
            name = item[0]
            tracks = self.library.playlists.get(name, [])
            if act == "activate":
                self.switch_view("pl:" + name)
            elif act == "play":
                self.play_list(tracks)
            elif act == "enqueue":
                self.enqueue(list(tracks))
            elif act == "remove" and self._confirm_twice(f"del:{name}", f"delete playlist '{name}'"):
                self.library.delete(name)
                self.notify_status(f"deleted '{name}'")
                self._refresh_view()
            return

        track: Track = item
        if act == "fav":
            if mode == "favs":
                act = "remove"
            else:
                self._toggle_fav(track)
                return
        if act == "pl":
            self._pick_playlist([track])
        elif act == "enqueue":
            self.enqueue([track])
        elif act == "activate":
            if mode == "queue":
                self.play_index(i)
            elif mode == "search":
                self.play_now(track)
            else:
                self.play_list(items, i)
        elif act == "remove":
            if mode == "queue":
                self._remove_from_queue(i)
            elif mode == "favs":
                self._toggle_fav(track)
            elif mode == "playlist":
                self.library.remove_from(self.view[3:], i)
                self._refresh_view()
        elif act in ("move_up", "move_down") and mode == "queue":
            j = i - 1 if act == "move_up" else i + 1
            if 0 <= j < len(self.queue):
                q = self.queue
                q[i], q[j] = q[j], q[i]
                if self.index == i:
                    self.index = j
                elif self.index == j:
                    self.index = i
                self.history.clear()
                self.tl.cursor = j
                self._refresh_view()
                self._schedule_state_save()

    def _remove_from_queue(self, i: int) -> None:
        self.queue.pop(i)
        self.history.clear()
        if i == self.index:
            if i < len(self.queue):
                self.play_index(i, record=False)
            else:
                self._stop()
        else:
            if i < self.index:
                self.index -= 1
            self._refresh_view()
        self._schedule_state_save()

    # -- toolbar actions ------------------------------------------------------

    def action_queue_clear(self) -> None:
        if not self.queue:
            return
        if self._confirm_twice("clear", "clear the queue"):
            self.queue = []
            self._stop()
            self._schedule_state_save()
            self.notify_status("queue cleared")

    def action_queue_mix(self) -> None:
        if len(self.queue) < 2:
            return
        cur = self.queue[self.index] if 0 <= self.index < len(self.queue) else None
        rest = [t for k, t in enumerate(self.queue) if k != self.index]
        random.shuffle(rest)
        self.queue = ([cur] if cur else []) + rest
        self.index = 0 if cur else -1
        self.history.clear()
        self._refresh_view()
        self._schedule_state_save()
        self.notify_status("queue shuffled")

    def action_queue_save(self) -> None:
        if not self.queue:
            self.notify_status("queue is empty")
            return

        def done(name: Optional[str]) -> None:
            if name:
                real = self.library.create(name, self.queue)
                self.notify_status(f"saved {len(self.queue)} tracks as '{real}'")
                self._refresh_view()

        self.push_screen(PromptScreen("save queue as playlist", "name", time.strftime("queue %d.%m %H:%M")), done)

    def action_search_play_all(self) -> None:
        self.play_list(self.results)

    def action_search_add_all(self) -> None:
        self.enqueue(list(self.results))

    def action_favs_play(self) -> None:
        self.play_list(self.library.favorites)

    def action_favs_add(self) -> None:
        self.enqueue(list(self.library.favorites))

    def action_list_new(self) -> None:
        def done(name: Optional[str]) -> None:
            if name:
                real = self.library.create(name)
                self.notify_status(f"created '{real}'")
                self._refresh_view()

        self.push_screen(PromptScreen("new playlist", "name"), done)

    def action_list_import(self) -> None:
        guess = self._q("#query", Input).value.strip()
        if not self._is_url(guess):
            guess = ""

        def done(url: Optional[str]) -> None:
            if url:
                self._import(url)

        self.push_screen(PromptScreen("import playlist (youtube / soundcloud url)", "https://...", guess), done)

    def action_list_back(self) -> None:
        if self.view.startswith("pl:"):
            self.switch_view("lists")

    def action_list_play(self) -> None:
        if self.view.startswith("pl:"):
            self.play_list(self.library.playlists.get(self.view[3:], []))

    def action_list_add(self) -> None:
        if self.view.startswith("pl:"):
            self.enqueue(list(self.library.playlists.get(self.view[3:], [])))

    def action_list_rename(self) -> None:
        if not self.view.startswith("pl:"):
            return
        old = self.view[3:]

        def done(name: Optional[str]) -> None:
            if name:
                new = self.library.rename(old, name)
                self.view = "pl:" + new
                self._refresh_view()

        self.push_screen(PromptScreen("rename playlist", "name", old), done)

    def action_list_delete(self) -> None:
        if not self.view.startswith("pl:"):
            return
        name = self.view[3:]
        if self._confirm_twice(f"del:{name}", f"delete playlist '{name}'"):
            self.library.delete(name)
            self.notify_status(f"deleted '{name}'")
            self.switch_view("lists")

    # -- input / search -------------------------------------------------------

    def action_focus_input(self) -> None:
        self._q("#query", Input).focus()

    def action_focus_list(self) -> None:
        if self.view == "lyrics":
            try:
                self._q("#lyrics-scroll").focus()
            except Exception:  # noqa: BLE001
                pass
        elif self.view == "fx":
            try:
                self._q("#fx-eq-0").focus()
            except Exception:  # noqa: BLE001
                pass
        else:
            self.tl.focus()

    def action_help(self) -> None:
        self.push_screen(HelpScreen())

    def action_toggle_source(self) -> None:
        self.source = "soundcloud" if self.source == "youtube" else "youtube"
        self._q("#b_src", AsciiButton).set(label="yt" if self.source == "youtube" else "sc")
        self._schedule_state_save()
        self.notify_status(f"search source: {self.source}")

    def action_submit_query(self) -> None:
        inp = self._q("#query", Input)
        raw = inp.value.strip()
        if raw:
            inp.value = ""
            self._submit(raw)

    def on_key(self, event: Any) -> None:
        if event.key == "tab" and isinstance(self.focused, Input) and self.focused.id == "query":
            event.stop()
            event.prevent_default()
            self.action_toggle_source()

    @on(Input.Submitted, "#query")
    def _query_submitted(self, event: Input.Submitted) -> None:
        raw = event.value.strip()
        event.input.value = ""
        if raw:
            self._submit(raw)

    @staticmethod
    def _is_url(raw: str) -> bool:
        low = raw.lower()
        return low.startswith(("http://", "https://", "www.")) or any(
            d in low for d in ("youtube.com", "youtu.be", "soundcloud.com")
        )

    def _submit(self, raw: str) -> None:
        low = raw.lower()
        source = self.source
        if low.startswith(("sc:", "yt:")):
            source = "soundcloud" if low.startswith("sc:") else "youtube"
            raw = raw[3:].strip()
        if self._is_url(raw):
            self._resolve(raw)
        else:
            self._search(raw, source)

    @work(thread=True, exclusive=True, group="search")
    def _search(self, query: str, source: str) -> None:
        self.call_from_thread(self._set_busy, f"searching {source}: {query}")
        try:
            tracks = search(query, source=source)
        except Exception as exc:  # noqa: BLE001
            self.call_from_thread(self._set_busy, None)
            self.call_from_thread(self.notify_status, f"search failed: {exc}", True, 8)
            return
        self.call_from_thread(self._on_results, query, tracks)

    def _on_results(self, query: str, tracks: list[Track]) -> None:
        self._set_busy(None)
        self.results = tracks
        self._cursors["search"] = 0
        if self.view != "search":
            self.switch_view("search")
        else:
            self.tl.cursor = 0
            self._refresh_view()
        self.tl.focus()
        self.notify_status(f"{len(tracks)} results for '{query}'  ::  enter/click plays, [+] queues")

    @work(thread=True, group="resolve")
    def _resolve(self, url: str) -> None:
        self.call_from_thread(self._set_busy, f"resolving {url}")
        try:
            title, tracks = resolve_url(url)
        except Exception as exc:  # noqa: BLE001
            self.call_from_thread(self._set_busy, None)
            self.call_from_thread(self.notify_status, f"can't resolve url: {exc}", True, 8)
            return
        self.call_from_thread(self._on_resolved, title, tracks)

    def _on_resolved(self, title: str, tracks: list[Track]) -> None:
        self._set_busy(None)
        if not tracks:
            self.notify_status("nothing found at that url", error=True)
        elif len(tracks) == 1:
            self.play_now(tracks[0])
        else:
            self.enqueue(tracks)
            self.notify_status(f"+{len(tracks)} from '{title}'  ::  [save as list] keeps it", secs=8)

    @work(thread=True, group="import")
    def _import(self, url: str) -> None:
        self.call_from_thread(self._set_busy, f"importing {url}")
        try:
            title, tracks = resolve_url(url)
        except Exception as exc:  # noqa: BLE001
            self.call_from_thread(self._set_busy, None)
            self.call_from_thread(self.notify_status, f"import failed: {exc}", True, 8)
            return
        self.call_from_thread(self._on_imported, title, tracks)

    def _on_imported(self, title: str, tracks: list[Track]) -> None:
        self._set_busy(None)
        if not tracks:
            self.notify_status("nothing to import", error=True)
            return
        name = self.library.create(title or "imported", tracks)
        self.notify_status(f"imported {len(tracks)} tracks as '{name}'")
        self.switch_view("pl:" + name)
