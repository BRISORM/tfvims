"""Transparent Textual Audio FX & EQ panel."""

from __future__ import annotations

from typing import Any

from rich.style import Style
from rich.text import Text
from textual.containers import Horizontal, Vertical
from textual.events import (
    Click,
    Key,
    MouseDown,
    MouseMove,
    MouseScrollDown,
    MouseScrollUp,
    MouseUp,
)
from textual.message import Message
from textual.widget import Widget
from textual.widgets import Static

from .ascii import bar
from .dsp import EQ_BANDS, PRESETS, DSPState
from .widgets import AsciiButton, pal


class _FxButton(AsciiButton):
    """AsciiButton variant that posts ``Pressed`` directly to its parent panel."""

    class Pressed(Message):
        def __init__(self, action: str) -> None:
            super().__init__()
            self.action = action

    async def on_click(self, event: Click) -> None:
        event.stop()
        self.post_message(self.Pressed(self.action))


class ParamSlider(Widget):
    """Focusable transparent ASCII slider with mouse click/drag/scroll and key control."""

    can_focus = True

    DEFAULT_CSS = """
    ParamSlider {
        height: 1;
        width: 1fr;
        background: transparent;
    }
    """

    class Changed(Message):
        def __init__(self, key: str, value: float) -> None:
            super().__init__()
            self.key = key
            self.value = value

    def __init__(
        self,
        key: str,
        label: str,
        min_val: float,
        max_val: float,
        step: float,
        value: float,
        *,
        unit: str = "",
        fmt: str = "{:.1f}",
        bipolar: bool = False,
        **kw: Any,
    ) -> None:
        super().__init__(**kw)
        self.key = key
        self.label = label
        self.min_val = float(min_val)
        self.max_val = float(max_val)
        self.step = float(step)
        self.value = max(self.min_val, min(self.max_val, float(value)))
        self.unit = unit
        self.fmt = fmt
        self.bipolar = bipolar
        self._drag = False
        self._bar = (12, 16)

    def set_value(self, value: float) -> None:
        clamped = max(self.min_val, min(self.max_val, float(value)))
        if abs(clamped - self.value) > 1e-6:
            self.value = clamped
            self.refresh()

    def _quantize(self, raw: float) -> float:
        clamped = max(self.min_val, min(self.max_val, raw))
        steps = round((clamped - self.min_val) / self.step)
        return round(max(self.min_val, min(self.max_val, self.min_val + steps * self.step)), 4)

    def _emit(self, raw: float) -> None:
        val = self._quantize(raw)
        if abs(val - self.value) > 1e-6:
            self.value = val
            self.refresh()
            self.post_message(self.Changed(self.key, self.value))

    def _value_at(self, x: int) -> float:
        start, width = self._bar
        frac = min(max((x - start + 1) / max(width, 1), 0.0), 1.0)
        return self.min_val + frac * (self.max_val - self.min_val)

    def render(self) -> Text:
        p = pal(self)
        w = max(24, self.size.width)
        lbl = f"{self.label:<10} "
        val_str = f" {self.fmt.format(self.value)}{self.unit}".rjust(9)
        bw = max(8, w - len(lbl) - len(val_str) - 2)
        start_x = len(lbl) + 1
        self._bar = (start_x, bw)

        span = max(1e-6, self.max_val - self.min_val)
        frac = (self.value - self.min_val) / span
        filled, head, rest = bar(frac, bw, fill="#", head="|", empty=".")

        lbl_style = Style(color=p["accent"], bold=True) if self.has_focus else Style(color=p["muted"])
        fill_style = Style(color=p["accent"] if self.has_focus else p["primary"], bold=self.has_focus)

        t = Text(no_wrap=True, end="")
        t.append(lbl, lbl_style)
        t.append("[", Style(color=p["muted"]))
        t.append(filled + head, fill_style)
        t.append(rest, Style(color=p["dim"]))
        t.append("]", Style(color=p["muted"]))
        t.append(val_str, Style(color=p["fg"]))
        return t

    def on_mouse_down(self, event: MouseDown) -> None:
        if event.button == 1:
            event.stop()
            self.focus()
            self._drag = True
            self.capture_mouse()
            self._emit(self._value_at(event.x))

    def on_mouse_move(self, event: MouseMove) -> None:
        if self._drag:
            event.stop()
            self._emit(self._value_at(event.x))

    def on_mouse_up(self, event: MouseUp) -> None:
        if self._drag:
            event.stop()
            self._drag = False
            self.release_mouse()

    def on_mouse_scroll_up(self, event: MouseScrollUp) -> None:
        event.stop()
        self._emit(self.value + self.step)

    def on_mouse_scroll_down(self, event: MouseScrollDown) -> None:
        event.stop()
        self._emit(self.value - self.step)

    def on_key(self, event: Key) -> None:
        if event.key in ("right", "up"):
            event.stop()
            self._emit(self.value + self.step)
        elif event.key in ("left", "down"):
            event.stop()
            self._emit(self.value - self.step)


def _fmt_band(hz: int) -> str:
    return f"{hz / 1000:.1f} kHz" if hz >= 1000 else f"{hz} Hz"


class AudioFxPanel(Vertical):
    """Transparent Audio FX & 5-band EQ panel."""

    DEFAULT_CSS = """
    AudioFxPanel {
        width: 1fr;
        height: 1fr;
        background: transparent;
        padding: 0 1;
        overflow-y: auto;
    }
    AudioFxPanel Horizontal {
        height: auto;
        width: 1fr;
        background: transparent;
        margin-bottom: 1;
    }
    AudioFxPanel .fx-heading {
        height: 1;
        color: $secondary;
        background: transparent;
    }
    """

    class Changed(Message):
        """Posted whenever any DSP parameter, preset, or toggle changes."""

        def __init__(self, state: DSPState) -> None:
            super().__init__()
            self.state = state

    def __init__(self, state: DSPState | None = None, **kw: Any) -> None:
        super().__init__(**kw)
        self.state = state.copy() if state is not None else DSPState()
        self._preset_btns: dict[str, _FxButton] = {}
        self._sliders: dict[str, ParamSlider] = {}
        self._pitch_btn: _FxButton | None = None
        self._bypass_btn: _FxButton | None = None
        self._reset_btn: _FxButton | None = None

    def compose(self):
        yield Static("presets", classes="fx-heading")
        with Horizontal(id="fx-presets"):
            for name in PRESETS:
                btn = _FxButton(name, f"preset:{name}")
                btn.active = self.state.preset == name
                self._preset_btns[name] = btn
                yield btn

        yield Static("5-band eq (-12..+12 dB)", classes="fx-heading")
        for i, hz in enumerate(EQ_BANDS):
            sl = ParamSlider(
                f"eq:{i}",
                _fmt_band(hz),
                -12.0,
                12.0,
                0.5,
                self.state.eq[i],
                unit=" dB",
                fmt="{:+.1f}",
                bipolar=True,
                id=f"fx-eq-{i}",
            )
            self._sliders[f"eq:{i}"] = sl
            yield sl

        yield Static("creative fx & rate", classes="fx-heading")
        fx_specs = (
            ("bass", "bass", 0.0, 15.0, 0.5, self.state.bass, " dB", "{:.1f}"),
            ("distortion", "drive", 0.0, 100.0, 5.0, self.state.distortion, "%", "{:.0f}"),
            ("reverb", "reverb", 0.0, 100.0, 5.0, self.state.reverb, "%", "{:.0f}"),
            ("speed", "speed", 0.5, 2.0, 0.02, self.state.speed, "x", "{:.2f}"),
        )
        for key, lbl, lo, hi, step, val, unit, fmt in fx_specs:
            sl = ParamSlider(key, lbl, lo, hi, step, val, unit=unit, fmt=fmt, id=f"fx-{key}")
            self._sliders[key] = sl
            yield sl

        with Horizontal(id="fx-toggles"):
            self._pitch_btn = _FxButton(
                "pitch:lock" if self.state.pitch_lock else "pitch:tape",
                "toggle:pitch",
                id="fx-pitch-btn",
            )
            self._pitch_btn.active = self.state.pitch_lock
            yield self._pitch_btn

            self._bypass_btn = _FxButton("bypass", "toggle:bypass", id="fx-bypass-btn")
            self._bypass_btn.active = self.state.bypass
            yield self._bypass_btn

            self._reset_btn = _FxButton("reset", "reset", id="fx-reset-btn")
            yield self._reset_btn

    def set_state(self, state: DSPState) -> None:
        """Sync UI controls to ``state`` without posting ``Changed``."""
        self.state = state.copy()
        self._sync_widgets()

    def _sync_widgets(self) -> None:
        for name, btn in self._preset_btns.items():
            btn.set(active=(self.state.preset == name))
        for i in range(len(EQ_BANDS)):
            if f"eq:{i}" in self._sliders:
                self._sliders[f"eq:{i}"].set_value(self.state.eq[i])
        for key, val in (
            ("bass", self.state.bass),
            ("distortion", self.state.distortion),
            ("reverb", self.state.reverb),
            ("speed", self.state.speed),
        ):
            if key in self._sliders:
                self._sliders[key].set_value(val)
        if self._pitch_btn is not None:
            self._pitch_btn.set(
                label="pitch:lock" if self.state.pitch_lock else "pitch:tape",
                active=self.state.pitch_lock,
            )
        if self._bypass_btn is not None:
            self._bypass_btn.set(active=self.state.bypass)

    def _emit_changed(self) -> None:
        self._sync_widgets()
        self.post_message(self.Changed(self.state.copy()))

    def on_param_slider_changed(self, event: ParamSlider.Changed) -> None:
        event.stop()
        key = event.key
        if key.startswith("eq:"):
            idx = int(key.split(":", 1)[1])
            self.state.eq[idx] = event.value
        elif key == "bass":
            self.state.bass = event.value
        elif key == "distortion":
            self.state.distortion = event.value
        elif key == "reverb":
            self.state.reverb = event.value
        elif key == "speed":
            self.state.speed = event.value
        self.state.preset = "custom"
        self._emit_changed()

    def on__fx_button_pressed(self, event: _FxButton.Pressed) -> None:
        event.stop()
        act = event.action
        if act.startswith("preset:"):
            name = act.split(":", 1)[1]
            if name in PRESETS:
                self.state = PRESETS[name].copy()
                self._emit_changed()
        elif act == "toggle:pitch":
            self.state.pitch_lock = not self.state.pitch_lock
            self.state.preset = "custom"
            self._emit_changed()
        elif act == "toggle:bypass":
            self.state.bypass = not self.state.bypass
            self._emit_changed()
        elif act == "reset":
            self.state = PRESETS["flat"].copy()
            self._emit_changed()
