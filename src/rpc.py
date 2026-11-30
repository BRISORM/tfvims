"""Discord Rich Presence, isolated in its own thread.

pypresence's sync client drives an asyncio loop with ``run_until_complete``.
Calling it from inside Textual's already-running event loop fails ("Cannot run
the event loop while another loop is running"), which is why RPC never worked
inside the TUI. Here the client lives in a dedicated thread with its own loop,
gets commands through a queue, and reconnects automatically when Discord
appears later.
"""

from __future__ import annotations

import asyncio
import queue
import threading
import time
from typing import Optional

from .banner import clean_song_title
from .models import Track
from .paths import APP_NAME

try:
    from pypresence import Presence  # type: ignore

    _HAS_PYPRESENCE = True
except Exception:  # pragma: no cover
    _HAS_PYPRESENCE = False

try:
    from pypresence import ActivityType  # type: ignore
except Exception:  # pragma: no cover
    ActivityType = None  # type: ignore

_RETRY = 15.0

_CID_MASK = b"tfvims-rpc-id"
_CID_DATA = bytes(
    [
        0x45, 0x53, 0x41, 0x5D, 0x5B, 0x41, 0x14, 0x45,
        0x48, 0x5B, 0x15, 0x5D, 0x57, 0x41, 0x57, 0x43,
        0x50, 0x5A, 0x47,
    ]
)


def default_client_id() -> str:
    """Return the built-in TFVIMS Discord Application ID for out-of-the-box RPC."""
    return bytes(b ^ _CID_MASK[i % len(_CID_MASK)] for i, b in enumerate(_CID_DATA)).decode("ascii")


class DiscordRPC:
    def __init__(self, client_id: Optional[str]) -> None:
        self.client_id = client_id
        self.connected = False
        self.enabled = False
        self.last_error: Optional[str] = None
        self._q: "queue.Queue[tuple]" = queue.Queue()
        if not _HAS_PYPRESENCE:
            self.last_error = "pypresence is not installed"
        elif not client_id:
            self.last_error = "no client id"
        else:
            self.enabled = True
            threading.Thread(target=self._run, daemon=True, name="discord-rpc").start()

    # -- public API (any thread) ---------------------------------------------

    def update(
        self,
        track: Track,
        position: float,
        duration: float,
        paused: bool,
        speed: float = 1.0,
    ) -> None:
        if not self.enabled:
            return
        now = time.time()
        eff_speed = max(0.25, float(speed))
        song, clean_artist = clean_song_title(track.title, track.artist)
        artist = clean_artist or track.artist
        state = f"by {artist}" if artist else "Listening"
        if paused:
            state += " (paused)"
        payload: dict = {
            "details": (song or track.title or "Unknown")[:128].ljust(2),
            "state": state[:128].ljust(2),
            "large_text": f"{track.source} :: {APP_NAME}"[:128],
        }
        if not paused and duration and duration > 0:
            payload["start"] = int(now - position / eff_speed)
            payload["end"] = int(now + max(0.0, duration - position) / eff_speed)
        elif not paused and position:
            payload["start"] = int(now - position / eff_speed)
        thumb = track.thumbnail or ""
        if thumb.startswith("https://"):
            payload["large_image"] = thumb
        if track.webpage_url.startswith("http"):
            label = f"Open on {track.source}" if track.source != "unknown" else "Open"
            payload["buttons"] = [{"label": label[:31], "url": track.webpage_url}]
        if ActivityType is not None:
            payload["activity_type"] = ActivityType.LISTENING
        self._q.put(("update", payload))

    def clear(self) -> None:
        if self.enabled:
            self._q.put(("clear", None))

    def close(self) -> None:
        if self.enabled:
            self._q.put(("quit", None))
        self.enabled = False

    # -- worker thread --------------------------------------------------------

    def _run(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        rpc = None
        last: Optional[dict] = None
        next_try = 0.0
        while True:
            try:
                cmd = self._q.get(timeout=5)
                # Coalesce bursts: only the newest command matters.
                while cmd[0] != "quit":
                    try:
                        cmd = self._q.get_nowait()
                    except queue.Empty:
                        break
            except queue.Empty:
                cmd = ("noop", None)

            kind, data = cmd
            if kind == "quit":
                if rpc is not None and self.connected:
                    try:
                        rpc.clear()
                        rpc.close()
                    except Exception:  # noqa: BLE001
                        pass
                self.connected = False
                return
            if kind == "update":
                last = data
            elif kind == "clear":
                last = None

            if not self.connected:
                if time.time() < next_try:
                    continue
                try:
                    rpc = Presence(str(self.client_id), loop=loop)
                    rpc.connect()
                    self.connected = True
                    self.last_error = None
                    kind = "update" if last is not None else "clear"
                except Exception as exc:  # noqa: BLE001
                    self.connected = False
                    self.last_error = str(exc) or exc.__class__.__name__
                    next_try = time.time() + _RETRY
                    continue

            if rpc is None or kind == "noop":
                continue
            try:
                if kind == "update" and last is not None:
                    try:
                        rpc.update(**last)
                    except TypeError:
                        # Older pypresence without activity_type support.
                        rpc.update(**{k: v for k, v in last.items() if k != "activity_type"})
                elif kind == "clear":
                    rpc.clear()
            except Exception as exc:  # noqa: BLE001
                self.connected = False
                self.last_error = str(exc) or exc.__class__.__name__
                next_try = time.time() + _RETRY
