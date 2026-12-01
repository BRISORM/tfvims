"""Control a headless mpv instance through its JSON IPC socket."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import tempfile
import threading
import time
from typing import Any, Callable, Optional

_OBSERVED_PROPERTIES = (
    "time-pos",
    "duration",
    "pause",
    "volume",
    "media-title",
    "paused-for-cache",
    "idle-active",
    "speed",
    "audio-pitch-correction",
)


class MPVController:
    """Spawns ``mpv --idle`` and drives it over a Unix socket.

    Callbacks (called from the reader thread):
        on_property(name, value)
        on_event(name, data)
    """

    def __init__(
        self,
        ytdl_path: Optional[str] = None,
        on_property: Optional[Callable[[str, Any], None]] = None,
        on_event: Optional[Callable[[str, dict], None]] = None,
        volume: int = 80,
    ) -> None:
        self.on_property = on_property
        self.on_event = on_event

        runtime = os.environ.get("XDG_RUNTIME_DIR") or tempfile.gettempdir()
        self._sock_path = os.path.join(runtime, f"tfvims-mpv-{os.getpid()}.sock")
        try:
            os.unlink(self._sock_path)
        except OSError:
            pass

        env = dict(os.environ)
        if ytdl_path:
            env["PATH"] = os.path.dirname(ytdl_path) + os.pathsep + env.get("PATH", "")

        args = [
            "mpv",
            "--no-video",
            "--no-terminal",
            "--really-quiet",
            "--no-force-window",
            "--audio-display=no",
            "--idle=yes",
            "--keep-open=no",
            "--ytdl=yes",
            "--ytdl-format=bestaudio/best",
            "--cache=yes",
            "--demuxer-max-bytes=150MiB",
            "--demuxer-max-back-bytes=150MiB",
            f"--volume={max(0, min(130, int(volume)))}",
            f"--input-ipc-server={self._sock_path}",
        ]
        if ytdl_path:
            args.append(f"--script-opts=ytdl_hook-ytdl_path={ytdl_path}")

        self._proc = subprocess.Popen(
            args,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=env,
        )

        self._sock: Optional[socket.socket] = None
        deadline = time.time() + 10
        while time.time() < deadline and self._proc.poll() is None:
            if os.path.exists(self._sock_path):
                try:
                    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                    s.connect(self._sock_path)
                    s.settimeout(0.5)
                    self._sock = s
                    break
                except OSError:
                    pass
            time.sleep(0.05)

        if self._sock is None:
            try:
                self._proc.kill()
            except Exception:  # noqa: BLE001
                pass
            raise RuntimeError("Could not connect to mpv IPC socket. Is `mpv` installed?")

        self._lock = threading.Lock()
        self._send_lock = threading.Lock()
        self._req_id = 0
        self._pending: dict[int, tuple[threading.Event, dict]] = {}
        self._running = True

        threading.Thread(target=self._read_loop, daemon=True, name="mpv-ipc").start()

        for i, prop in enumerate(_OBSERVED_PROPERTIES, start=1):
            self.send(["observe_property", i, prop])

    # -- low level -----------------------------------------------------------

    def _send_raw(self, obj: dict) -> None:
        if self._sock is None:
            return
        data = (json.dumps(obj) + "\n").encode("utf-8")
        try:
            with self._send_lock:
                self._sock.sendall(data)
        except OSError:
            pass

    def send(self, cmd: list) -> None:
        """Fire-and-forget command (never blocks the UI)."""
        self._send_raw({"command": cmd})

    def command(self, cmd: list, timeout: float = 5.0) -> dict:
        """Send a command and wait for its reply."""
        with self._lock:
            self._req_id += 1
            rid = self._req_id
            ev = threading.Event()
            holder: dict = {}
            self._pending[rid] = (ev, holder)
        self._send_raw({"command": cmd, "request_id": rid})
        if not ev.wait(timeout):
            with self._lock:
                self._pending.pop(rid, None)
            return {"error": "timeout"}
        return holder.get("msg", {})

    def _dispatch(self, msg: dict) -> None:
        rid = msg.get("request_id")
        if rid is not None and "event" not in msg:
            with self._lock:
                item = self._pending.pop(rid, None)
            if item:
                item[1]["msg"] = msg
                item[0].set()
            return
        event = msg.get("event")
        if not event:
            return
        try:
            if event == "property-change":
                if self.on_property and msg.get("name"):
                    self.on_property(msg["name"], msg.get("data"))
            elif self.on_event:
                self.on_event(event, msg)
        except Exception:  # noqa: BLE001
            pass

    def _read_loop(self) -> None:
        buf = b""
        while self._running and self._sock is not None:
            try:
                data = self._sock.recv(65536)
            except socket.timeout:
                continue
            except OSError:
                break
            if not data:
                break
            buf += data
            while b"\n" in buf:
                raw, buf = buf.split(b"\n", 1)
                if not raw.strip():
                    continue
                try:
                    msg = json.loads(raw.decode("utf-8"))
                except (ValueError, UnicodeDecodeError):
                    continue
                self._dispatch(msg)

    # -- public API ----------------------------------------------------------

    @property
    def alive(self) -> bool:
        return self._proc.poll() is None

    def play(self, url: str) -> None:
        self.send(["loadfile", url, "replace"])
        self.send(["set_property", "pause", False])

    def set_pause(self, paused: bool) -> None:
        self.send(["set_property", "pause", bool(paused)])

    def set_loop_file(self, enabled: bool) -> None:
        self.send(["set_property", "loop-file", "inf" if enabled else "no"])

    def seek(self, seconds: float, absolute: bool = False) -> None:
        self.send(["seek", float(seconds), "absolute" if absolute else "relative"])

    def set_volume(self, value: int) -> None:
        self.send(["set_property", "volume", max(0, min(130, int(value)))])

    def set_speed(self, speed: float) -> None:
        self.send(["set_property", "speed", max(0.5, min(2.0, float(speed)))])

    def set_pitch_correction(self, enabled: bool) -> None:
        self.send(["set_property", "audio-pitch-correction", bool(enabled)])

    def set_af(self, chain: str) -> dict:
        return self.command(["set_property", "af", chain], timeout=1.0)

    def af_command(self, label: str, cmd: str, arg: str) -> None:
        self.send(["af-command", label, cmd, arg])

    def stop(self) -> None:
        self.send(["stop"])

    def quit(self) -> None:
        self.send(["quit"])
        self._running = False
        try:
            self._proc.wait(timeout=1.5)
        except Exception:  # noqa: BLE001
            try:
                self._proc.terminate()
            except Exception:  # noqa: BLE001
                pass
        try:
            if self._sock:
                self._sock.close()
        except OSError:
            pass
        try:
            os.unlink(self._sock_path)
        except OSError:
            pass
