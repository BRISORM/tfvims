"""Unbuffered 60 FPS audio spectrum reader via `cava` raw ASCII output."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import threading
from typing import Optional

_CONFIG = """
[general]
bars = {bars}
framerate = {framerate}
sleep_timer = 0
autosens = 1

[output]
method = raw
raw_target = /dev/stdout
data_format = ascii
ascii_max_range = 1000
bar_delimiter = 59
frame_delimiter = 10
channels = mono

[smoothing]
noise_reduction = 28
"""


class Cava:
    """Spawns `cava` with unbuffered OS reads so frames never lag behind."""

    def __init__(self, bars: int = 128, framerate: int = 60) -> None:
        self.bars = bars
        self.framerate = framerate
        self.frame: list[float] = []
        self.alive = False
        self._proc: Optional[subprocess.Popen] = None
        self._cfg: Optional[str] = None

    @staticmethod
    def available() -> bool:
        return shutil.which("cava") is not None

    def start(self) -> bool:
        if not self.available():
            return False
        fd, self._cfg = tempfile.mkstemp(prefix="tfvims-cava-", suffix=".conf")
        with os.fdopen(fd, "w") as fh:
            fh.write(_CONFIG.format(bars=self.bars, framerate=self.framerate))
        try:
            self._proc = subprocess.Popen(
                ["cava", "-p", self._cfg],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL,
                bufsize=0,
            )
        except OSError:
            return False
        self.alive = True
        threading.Thread(target=self._read, daemon=True, name="cava-60fps").start()
        return True

    def _read(self) -> None:
        assert self._proc and self._proc.stdout
        fd = self._proc.stdout.fileno()
        tail = b""
        while self.alive:
            try:
                chunk = os.read(fd, 8192)
            except OSError:
                break
            if not chunk:
                break
            data = tail + chunk
            if b"\n" not in data:
                tail = data[-512:]
                continue
            parts = data.split(b"\n")
            tail = parts[-1]
            # Always jump straight to the freshest complete frame (zero queue lag)
            for raw in reversed(parts[:-1]):
                line = raw.strip().rstrip(b";")
                if not line:
                    continue
                try:
                    self.frame = [int(v) * 0.001 for v in line.split(b";") if v]
                    break
                except ValueError:
                    continue
        self.alive = False

    def stop(self) -> None:
        self.alive = False
        if self._proc:
            try:
                self._proc.terminate()
                self._proc.wait(timeout=1)
            except Exception:  # noqa: BLE001
                pass
        if self._cfg:
            try:
                os.unlink(self._cfg)
            except OSError:
                pass
