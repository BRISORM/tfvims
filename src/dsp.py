"""Pure-Python audio DSP state, presets, and mpv lavfi filter graph builder."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

EQ_BANDS: tuple[int, ...] = (60, 230, 910, 3600, 14000)


def _clamp(val: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, float(val)))


@dataclass
class DSPState:
    """Real-time audio DSP parameters."""

    eq: list[float] = field(default_factory=lambda: [0.0, 0.0, 0.0, 0.0, 0.0])
    bass: float = 0.0
    distortion: float = 0.0
    reverb: float = 0.0
    speed: float = 1.0
    pitch_lock: bool = True
    bypass: bool = False
    preset: str = "flat"

    def __post_init__(self) -> None:
        bands = list(self.eq)[: len(EQ_BANDS)]
        while len(bands) < len(EQ_BANDS):
            bands.append(0.0)
        self.eq = [round(_clamp(v, -12.0, 12.0), 2) for v in bands]
        self.bass = round(_clamp(self.bass, 0.0, 15.0), 2)
        self.distortion = round(_clamp(self.distortion, 0.0, 100.0), 1)
        self.reverb = round(_clamp(self.reverb, 0.0, 100.0), 1)
        self.speed = round(_clamp(self.speed, 0.5, 2.0), 2)
        self.pitch_lock = bool(self.pitch_lock)
        self.bypass = bool(self.bypass)
        self.preset = str(self.preset or "flat")

    def copy(self) -> "DSPState":
        return DSPState(
            eq=list(self.eq),
            bass=self.bass,
            distortion=self.distortion,
            reverb=self.reverb,
            speed=self.speed,
            pitch_lock=self.pitch_lock,
            bypass=self.bypass,
            preset=self.preset,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "eq": list(self.eq),
            "bass": self.bass,
            "distortion": self.distortion,
            "reverb": self.reverb,
            "speed": self.speed,
            "pitch_lock": self.pitch_lock,
            "bypass": self.bypass,
            "preset": self.preset,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any] | None) -> "DSPState":
        if not isinstance(d, dict):
            return cls()
        raw_eq = d.get("eq")
        eq = [float(x) for x in raw_eq] if isinstance(raw_eq, (list, tuple)) else [0.0] * len(EQ_BANDS)
        return cls(
            eq=eq,
            bass=float(d.get("bass", 0.0)),
            distortion=float(d.get("distortion", 0.0)),
            reverb=float(d.get("reverb", 0.0)),
            speed=float(d.get("speed", 1.0)),
            pitch_lock=bool(d.get("pitch_lock", True)),
            bypass=bool(d.get("bypass", False)),
            preset=str(d.get("preset", "flat")),
        )

    def status_label(self) -> str:
        """Return a concise status string for the TUI status bar."""
        if self.bypass:
            return "bypass"
        if self.speed < 0.99:
            return f"slowed {self.speed:.2f}x"
        if self.speed > 1.01:
            return f"fast {self.speed:.2f}x"
        parts: list[str] = []
        if self.bass >= 0.5:
            parts.append("bass")
        if self.distortion >= 0.5:
            parts.append("dist")
        if self.reverb >= 0.5:
            parts.append("rev")
        if not parts and any(abs(g) >= 0.25 for g in self.eq):
            parts.append("eq")
        return "+".join(parts) if parts else "flat"


PRESETS: dict[str, DSPState] = {
    "flat": DSPState(preset="flat"),
    "bass boost": DSPState(
        eq=[4.5, 2.5, 0.0, 0.5, 1.0],
        bass=7.5,
        preset="bass boost",
    ),
    "phonk": DSPState(
        eq=[5.0, 2.0, -1.5, 2.5, 3.0],
        bass=8.0,
        distortion=42.0,
        reverb=15.0,
        preset="phonk",
    ),
    "slowed + reverb": DSPState(
        eq=[1.5, 0.5, 0.0, -1.0, -2.0],
        bass=2.5,
        reverb=55.0,
        speed=0.84,
        pitch_lock=False,
        preset="slowed + reverb",
    ),
    "nightcore": DSPState(
        eq=[1.0, 0.0, 1.0, 2.5, 3.0],
        speed=1.24,
        pitch_lock=False,
        preset="nightcore",
    ),
    "vocal": DSPState(
        eq=[-3.0, -1.0, 3.5, 4.0, 1.5],
        preset="vocal",
    ),
}


def build_af_chain(state: DSPState) -> str:
    """Build a labeled mpv ``lavfi`` audio filter chain for ``state``."""
    if state.bypass:
        return ""

    filters: list[str] = []
    for i, (freq, gain) in enumerate(zip(EQ_BANDS, state.eq)):
        if abs(gain) >= 0.05:
            filters.append(f"@eq{i}:lavfi=[equalizer=f={freq}:t=q:w=1.4:g={gain:.2f}]")

    if state.bass >= 0.05:
        filters.append(f"@bass:lavfi=[bass=g={state.bass:.2f}:f=100:w=0.5]")

    if state.distortion >= 0.5:
        d = _clamp(state.distortion, 0.0, 100.0) / 100.0
        thresh = max(0.05, 1.0 - 0.85 * d)
        param = 1.0 + 2.0 * d
        out_gain = 1.0 + 0.35 * d
        filters.append(
            f"@dist:lavfi=[asoftclip=type=tanh:threshold={thresh:.3f}:param={param:.3f}:output={out_gain:.3f}]"
        )

    if state.reverb >= 0.5:
        r = _clamp(state.reverb, 0.0, 100.0) / 100.0
        out_gain = 0.72 + 0.16 * r
        d1 = 0.20 + 0.45 * r
        d2 = 0.12 + 0.35 * r
        filters.append(f"@rev:lavfi=[aecho=0.8:{out_gain:.3f}:55|90:{d1:.3f}|{d2:.3f}]")

    if not filters:
        return ""

    has_positive_gain = (
        any(g > 0.05 for g in state.eq)
        or state.bass >= 0.05
        or state.distortion >= 0.5
    )
    if has_positive_gain:
        filters.append("@lim:lavfi=[alimiter=limit=0.95:attack=5:release=50]")

    return ",".join(filters)
