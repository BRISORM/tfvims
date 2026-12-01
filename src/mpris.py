"""Native D-Bus MPRIS2 server (`org.mpris.MediaPlayer2.tfvims`).

Exposes full track metadata (`xesam:title`, `xesam:artist`, `xesam:album`,
`xesam:url`, `mpris:artUrl`, `mpris:length`, `Position`, `PlaybackStatus`,
`LoopStatus`, `Shuffle`, `Volume`) and bidirectional transport controls to
desktop shells (Quickshell / Serpantinum, Waybar, playerctl, media keys, and
MPRIS-based Discord RPC bridges).
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, Any, Optional

from .banner import clean_song_title
from .paths import APP_ID, APP_NAME, MPRIS_BUS, MPRIS_TRACK_PREFIX

if TYPE_CHECKING:
    from .app import MusicApp
    from .models import Track

try:
    from dbus_fast import BusType, Variant
    from dbus_fast.aio import MessageBus
    from dbus_fast.constants import PropertyAccess
    from dbus_fast.service import ServiceInterface, dbus_property, method, signal

    _HAS_DBUS = True
except Exception:  # pragma: no cover
    _HAS_DBUS = False

MPRIS_PATH = "/org/mpris/MediaPlayer2"
NO_TRACK = "/org/mpris/MediaPlayer2/TrackList/NoTrack"

_LOOP_TO_REPEAT = {"None": 0, "Playlist": 1, "Track": 2}
_REPEAT_TO_LOOP = {0: "None", 1: "Playlist", 2: "Track"}


def build_metadata(track: Optional["Track"], index: int, duration: float) -> dict[str, Any]:
    if track is None:
        return {"mpris:trackid": Variant("o", NO_TRACK)}

    tid_hash = abs(hash(track.webpage_url)) & 0xFFFFFFFF
    track_id = f"{MPRIS_TRACK_PREFIX}/t_{max(0, index)}_{tid_hash:x}"
    song, artist = clean_song_title(track.title, track.artist)
    meta: dict[str, Any] = {
        "mpris:trackid": Variant("o", track_id),
        "xesam:title": Variant("s", song or track.title or "Unknown"),
        "xesam:artist": Variant("as", [artist] if artist else ([track.artist] if track.artist else [])),
        "xesam:album": Variant("s", track.source or APP_NAME),
    }
    if track.webpage_url:
        meta["xesam:url"] = Variant("s", track.webpage_url)
    if track.thumbnail:
        meta["mpris:artUrl"] = Variant("s", track.thumbnail)
    dur = duration or track.duration or 0.0
    if dur > 0:
        meta["mpris:length"] = Variant("x", int(dur * 1_000_000))
    return meta


if _HAS_DBUS:

    class _RootInterface(ServiceInterface):
        def __init__(self, app: "MusicApp") -> None:
            super().__init__("org.mpris.MediaPlayer2")
            self._app = app

        @method()
        def Raise(self):
            pass

        @method()
        def Quit(self):
            self._app.exit()

        @dbus_property(access=PropertyAccess.READ)
        def CanQuit(self) -> "b":  # type: ignore[name-defined]
            return True

        @dbus_property(access=PropertyAccess.READ)
        def CanRaise(self) -> "b":  # type: ignore[name-defined]
            return False

        @dbus_property(access=PropertyAccess.READ)
        def HasTrackList(self) -> "b":  # type: ignore[name-defined]
            return False

        @dbus_property(access=PropertyAccess.READ)
        def Identity(self) -> "s":  # type: ignore[name-defined]
            return APP_NAME

        @dbus_property(access=PropertyAccess.READ)
        def DesktopEntry(self) -> "s":  # type: ignore[name-defined]
            return APP_ID

        @dbus_property(access=PropertyAccess.READ)
        def SupportedUriSchemes(self) -> "as":  # type: ignore[name-defined]
            return ["http", "https"]

        @dbus_property(access=PropertyAccess.READ)
        def SupportedMimeTypes(self) -> "as":  # type: ignore[name-defined]
            return ["audio/mpeg", "audio/mp4", "audio/ogg", "audio/webm"]

    class _PlayerInterface(ServiceInterface):
        def __init__(self, app: "MusicApp") -> None:
            super().__init__("org.mpris.MediaPlayer2.Player")
            self._app = app

        def _status_str(self) -> str:
            if self._app.current is None:
                return "Stopped"
            return "Paused" if self._app.paused else "Playing"

        def _dur_sec(self) -> float:
            return self._app.dur or (self._app.current.duration if self._app.current else 0.0) or 0.0

        # -- methods ----------------------------------------------------------

        @method()
        def Next(self):
            self._app.action_next_track()

        @method()
        def Previous(self):
            self._app.action_prev_track()

        @method()
        def Pause(self):
            if self._app.current is not None and not self._app.paused:
                self._app.action_toggle_pause()

        @method()
        def PlayPause(self):
            self._app.action_toggle_pause()

        @method()
        def Stop(self):
            self._app._stop()

        @method()
        def Play(self):
            if self._app.current is None or self._app.paused:
                self._app.action_toggle_pause()

        @method()
        def Seek(self, offset: "x"):  # type: ignore[name-defined]
            if self._app.current is None:
                return
            delta = float(offset) / 1_000_000.0
            self._app.mpv.seek(delta, absolute=False)
            new_pos = max(0.0, (self._app.pos or 0.0) + delta)
            self._app.pos = new_pos
            self._app._rpc_dirty = True
            self.Seeked(int(new_pos * 1_000_000))

        @method()
        def SetPosition(self, track_id: "o", position: "x"):  # type: ignore[name-defined]
            _ = track_id
            if self._app.current is None:
                return
            sec = max(0.0, float(position) / 1_000_000.0)
            self._app.mpv.seek(sec, absolute=True)
            self._app.pos = sec
            self._app._rpc_dirty = True
            self.Seeked(int(position))

        @method()
        def OpenUri(self, uri: "s"):  # type: ignore[name-defined]
            if uri:
                self._app._submit(uri)

        # -- signals ----------------------------------------------------------

        @signal()
        def Seeked(self, position: "x") -> "x":  # type: ignore[name-defined]
            return int(position)

        # -- properties -------------------------------------------------------

        @dbus_property(access=PropertyAccess.READ)
        def PlaybackStatus(self) -> "s":  # type: ignore[name-defined]
            return self._status_str()

        @dbus_property()
        def LoopStatus(self) -> "s":  # type: ignore[name-defined]
            return _REPEAT_TO_LOOP.get(self._app.repeat, "None")

        @LoopStatus.setter
        def LoopStatus(self, val: "s"):  # type: ignore[name-defined]
            if val in _LOOP_TO_REPEAT:
                fn = getattr(self._app, "set_repeat", None)
                if callable(fn):
                    fn(_LOOP_TO_REPEAT[val])
                else:
                    self._app.repeat = _LOOP_TO_REPEAT[val]
                    self._app._ui_tick()

        @dbus_property()
        def Rate(self) -> "d":  # type: ignore[name-defined]
            return float(getattr(self._app, "speed", 1.0))

        @Rate.setter
        def Rate(self, val: "d"):  # type: ignore[name-defined]
            fn = getattr(self._app, "set_playback_speed", None)
            if callable(fn):
                fn(max(0.5, min(2.0, float(val))))

        @dbus_property()
        def Shuffle(self) -> "b":  # type: ignore[name-defined]
            return bool(self._app.shuffle)

        @Shuffle.setter
        def Shuffle(self, val: "b"):  # type: ignore[name-defined]
            self._app.shuffle = bool(val)
            self._app._ui_tick()

        @dbus_property(access=PropertyAccess.READ)
        def Metadata(self) -> "a{sv}":  # type: ignore[name-defined]
            return build_metadata(self._app.current, self._app.index, self._dur_sec())

        @dbus_property()
        def Volume(self) -> "d":  # type: ignore[name-defined]
            return round(self._app.volume / 100.0, 3)

        @Volume.setter
        def Volume(self, val: "d"):  # type: ignore[name-defined]
            self._app._set_volume(int(round(max(0.0, min(1.0, float(val))) * 100)))

        @dbus_property(access=PropertyAccess.READ)
        def Position(self) -> "x":  # type: ignore[name-defined]
            return int((self._app.pos or 0.0) * 1_000_000)

        @dbus_property(access=PropertyAccess.READ)
        def MinimumRate(self) -> "d":  # type: ignore[name-defined]
            return 0.5

        @dbus_property(access=PropertyAccess.READ)
        def MaximumRate(self) -> "d":  # type: ignore[name-defined]
            return 2.0

        @dbus_property(access=PropertyAccess.READ)
        def CanGoNext(self) -> "b":  # type: ignore[name-defined]
            return bool(self._app.queue)

        @dbus_property(access=PropertyAccess.READ)
        def CanGoPrevious(self) -> "b":  # type: ignore[name-defined]
            return bool(self._app.queue)

        @dbus_property(access=PropertyAccess.READ)
        def CanPlay(self) -> "b":  # type: ignore[name-defined]
            return bool(self._app.current is not None or self._app.queue)

        @dbus_property(access=PropertyAccess.READ)
        def CanPause(self) -> "b":  # type: ignore[name-defined]
            return self._app.current is not None

        @dbus_property(access=PropertyAccess.READ)
        def CanSeek(self) -> "b":  # type: ignore[name-defined]
            return bool(self._app.current is not None and self._dur_sec() > 0)

        @dbus_property(access=PropertyAccess.READ)
        def CanControl(self) -> "b":  # type: ignore[name-defined]
            return True


class MprisServer:
    """Async MPRIS2 wrapper running on Textual's asyncio loop."""

    def __init__(self, app: "MusicApp", enabled: bool = True) -> None:
        self._app = app
        self.enabled = enabled and _HAS_DBUS
        self.active = False
        self.bus_name = ""
        self._bus: Optional["MessageBus"] = None
        self._player: Optional["_PlayerInterface"] = None
        self._last_sig: Optional[tuple] = None

    async def start(self) -> bool:
        if not self.enabled:
            return False
        try:
            bus = await MessageBus(bus_type=BusType.SESSION).connect()
            root = _RootInterface(self._app)
            player = _PlayerInterface(self._app)
            bus.export(MPRIS_PATH, root)
            bus.export(MPRIS_PATH, player)
            name = MPRIS_BUS
            try:
                await bus.request_name(name)
            except Exception:  # noqa: BLE001
                name = f"{MPRIS_BUS}.instance{os.getpid()}"
                await bus.request_name(name)
            self._bus = bus
            self._player = player
            self.bus_name = name
            self.active = True
            self.sync(force=True)
            return True
        except Exception:  # noqa: BLE001
            self.active = False
            return False

    def sync(self, force: bool = False) -> None:
        """Emit `PropertiesChanged` only for properties that actually changed."""
        if not self.active or self._player is None:
            return
        tr = self._app.current
        dur = self._player._dur_sec()
        status = self._player._status_str()
        loop = _REPEAT_TO_LOOP.get(self._app.repeat, "None")
        shuf = bool(self._app.shuffle)
        vol = round(self._app.volume / 100.0, 3)
        has_q = bool(self._app.queue)
        rate = round(float(getattr(self._app, "speed", 1.0)), 3)

        meta_sig = (
            tr.webpage_url if tr else "",
            tr.title if tr else "",
            tr.artist if tr else "",
            tr.thumbnail if tr else "",
            int(dur),
            self._app.index,
        )
        full_sig = (status, meta_sig, loop, shuf, vol, has_q, rate)
        if not force and full_sig == self._last_sig:
            return

        changed: dict[str, Any] = {}
        prev = self._last_sig
        if force or prev is None or prev[0] != status:
            changed["PlaybackStatus"] = status
        if force or prev is None or prev[1] != meta_sig:
            changed["Metadata"] = build_metadata(tr, self._app.index, dur)
            changed["CanPause"] = tr is not None
            changed["CanSeek"] = bool(tr is not None and dur > 0)
        if force or prev is None or prev[2] != loop:
            changed["LoopStatus"] = loop
        if force or prev is None or prev[3] != shuf:
            changed["Shuffle"] = shuf
        if force or prev is None or prev[4] != vol:
            changed["Volume"] = vol
        if force or prev is None or prev[5] != has_q:
            changed["CanGoNext"] = has_q
            changed["CanGoPrevious"] = has_q
            changed["CanPlay"] = bool(tr is not None or has_q)
        if force or prev is None or prev[6] != rate:
            changed["Rate"] = rate

        self._last_sig = full_sig
        if changed:
            try:
                self._player.emit_properties_changed(changed)
            except Exception:  # noqa: BLE001
                pass
        if prev is not None and prev[6] != rate:
            self.emit_seeked(self._app.pos or 0.0)

    def emit_seeked(self, seconds: float) -> None:
        if self.active and self._player is not None:
            try:
                self._player.Seeked(int(max(0.0, seconds) * 1_000_000))
            except Exception:  # noqa: BLE001
                pass

    def close(self) -> None:
        self.active = False
        if self._bus is not None:
            try:
                self._bus.disconnect()
            except Exception:  # noqa: BLE001
                pass
            self._bus = None
