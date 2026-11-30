"""Modal ASCII dialogs (transparent-friendly)."""

from __future__ import annotations

from rich.style import Style
from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.events import Click
from textual.screen import ModalScreen
from textual.widgets import Input, Static

from .banner import build_banner_5
from .widgets import AsciiButton, pal

_MODAL_CSS = """
{name} {{
    align: center middle;
    background: ansi_default;
}}
{name} #box {{
    width: 66;
    max-width: 95%;
    height: auto;
    max-height: 90%;
    border: ascii $accent;
    border-title-color: $primary;
    border-title-style: bold;
    background: $panel;
    padding: 0 1;
}}
{name} Input {{
    border: none;
    height: 1;
    padding: 0 1;
    margin: 1 0;
    background: $surface;
}}
{name} .btns {{
    height: 1;
    width: 100%;
    align-horizontal: right;
}}
"""


class _Modal(ModalScreen):
    BINDINGS = [Binding("escape", "cancel", show=False)]

    def action_cancel(self) -> None:
        self.dismiss(None)

    def on_click(self, event: Click) -> None:
        if event.widget is self:
            self.dismiss(None)


class PromptScreen(_Modal):
    DEFAULT_CSS = _MODAL_CSS.format(name="PromptScreen")

    def __init__(self, title: str, placeholder: str = "", value: str = "") -> None:
        super().__init__()
        self._title = title
        self._placeholder = placeholder
        self._value = value

    def compose(self) -> ComposeResult:
        with Vertical(id="box") as box:
            box.border_title = f" {self._title} "
            yield Input(value=self._value, placeholder=self._placeholder, id="prompt")
            with Horizontal(classes="btns"):
                yield AsciiButton("ok", "screen.ok")
                yield AsciiButton("cancel", "screen.cancel")

    def on_mount(self) -> None:
        self.query_one(Input).focus()

    @on(Input.Submitted)
    def _submitted(self) -> None:
        self.action_ok()

    def action_ok(self) -> None:
        value = self.query_one(Input).value.strip()
        self.dismiss(value or None)


class PickScreen(_Modal):
    DEFAULT_CSS = _MODAL_CSS.format(name="PickScreen") + """
    PickScreen #opts { height: auto; max-height: 20; margin: 1 0; background: transparent; }
    PickScreen #opts AsciiButton { width: 100%; }
    """

    def __init__(self, title: str, options: list[str], allow_new: bool = True) -> None:
        super().__init__()
        self._title = title
        self._options = options
        self._allow_new = allow_new

    def compose(self) -> ComposeResult:
        with Vertical(id="box") as box:
            box.border_title = f" {self._title} "
            with VerticalScroll(id="opts"):
                for i, name in enumerate(self._options):
                    yield AsciiButton(f" {i + 1:>2}. {name} ", f"screen.pick({i})")
                if not self._options:
                    yield Static("  (no playlists yet)")
            with Horizontal(classes="btns"):
                if self._allow_new:
                    yield AsciiButton("+ new playlist", "screen.new")
                yield AsciiButton("cancel", "screen.cancel")

    def action_pick(self, index: int) -> None:
        self.dismiss(self._options[index])

    def action_new(self) -> None:
        def done(name: str | None) -> None:
            if name:
                self.dismiss("\x00" + name)

        self.app.push_screen(PromptScreen("new playlist", "name"), done)


HELP = [
    ("space", "play / pause"),
    ("n / p", "next / previous"),
    ("<- / ->", "seek -5s / +5s"),
    ("+ / -", "volume"),
    ("s / r", "shuffle / repeat (off, all, one)"),
    ("v / m", "cover style / spectrum style (or click)"),
    ("c / g", "toggle custom cover / import custom cover"),
    ("F", "toggle frame rate (60 / 24 fps)"),
    ("x", "toggle audio DSP bypass"),
    (", / .", "nudge lyrics offset -100ms / +100ms"),
    ("z / Z", "terminal font smaller / bigger"),
    ("1..6", "tabs: queue, search, favs, lists, 5:lyrics, 6:fx"),
    ("tab", "cycle tabs (or yt <-> sc in search input)"),
    ("/", "search or paste url"),
    ("enter / a", "play selected / add selected to queue"),
    ("f / l / d", "favorite / add to playlist / remove"),
    ("J / K", "move track down / up in queue"),
    ("q", "quit"),
]


class HelpScreen(_Modal):
    DEFAULT_CSS = _MODAL_CSS.format(name="HelpScreen") + """
    HelpScreen #box { width: 74; }
    """
    BINDINGS = [Binding("escape,q,question_mark", "cancel", show=False)]

    def compose(self) -> ComposeResult:
        with Vertical(id="box") as box:
            box.border_title = " help "
            yield Static(id="help")
            with Horizontal(classes="btns"):
                yield AsciiButton("close", "screen.cancel")

    def on_mount(self) -> None:
        p = pal(self)
        t = Text(no_wrap=True, overflow="crop", end="")
        for line in build_banner_5("HELP"):
            t.append("  " + line + "\n", Style(color=p["primary"], bold=True))
        t.append("\n")
        for key, desc in HELP:
            t.append(f"  {key:>9}  ", Style(color=p["accent"], bold=True))
            t.append(desc + "\n", Style(color=p["fg"]))
        self.query_one("#help", Static).update(t)
