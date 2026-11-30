"""Terminal window font-size controller for ultra-dense micro-ASCII mode.

Uses TWO mechanisms for Kitty:
  1. On startup (before Textual enters raw mode): `kitten @ set-font-size <pt>`
     to verify remote control works in the current OS window.
  2. At runtime (`[z-]` / `[z+]`) and on exit (`restore()`): writes the raw
     `@kitty-cmd` DCS escape sequence with `"no_response": true` directly to
     `/dev/tty`, so it never collides with Textual's stdin reader and takes <1ms.
"""

from __future__ import annotations

import atexit
import json
import os
import shutil
import subprocess
import sys
from typing import Optional

from .paths import APP_ID, APP_NAME


def _write_kitty_dcs(payload: dict) -> bool:
    """Send a fire-and-forget `@kitty-cmd` directly to `/dev/tty`."""
    msg = {
        "cmd": "set-font-size",
        "version": [0, 51, 1],
        "no_response": True,
        "payload": payload,
    }
    raw = b"\x1bP@kitty-cmd" + json.dumps(msg, separators=(",", ":")).encode("ascii") + b"\x1b\\"
    try:
        fd = os.open("/dev/tty", os.O_WRONLY | os.O_NOCTTY)
        try:
            os.write(fd, raw)
        finally:
            os.close(fd)
        return True
    except OSError:
        return False


class TerminalZoom:
    MIN_PT = 3.5
    MAX_PT = 28.0

    def __init__(self, target_pt: Optional[float] = None) -> None:
        self.backend: Optional[str] = self._detect()
        self.active = False
        self.current_pt: Optional[float] = None
        self.failed_initial = False
        self._restored = False
        atexit.register(self.restore)
        if target_pt is not None and target_pt > 0:
            if not self.set_size_initial(target_pt):
                self.failed_initial = True

    @staticmethod
    def _detect() -> Optional[str]:
        if os.environ.get("KITTY_PID") or os.environ.get("KITTY_WINDOW_ID"):
            return "kitty"
        if os.environ.get("ALACRITTY_SOCKET") and shutil.which("alacritty"):
            return "alacritty"
        return None

    def _clean_env(self) -> dict[str, str]:
        return {
            k: v
            for k, v in os.environ.items()
            if k not in ("PYTHONHOME", "PYTHONPATH", "LD_LIBRARY_PATH")
        }

    def set_size_initial(self, pt: float) -> bool:
        """Called BEFORE Textual starts: checks whether this window allows zoom."""
        pt = round(max(self.MIN_PT, min(self.MAX_PT, float(pt))), 1)
        ok = False
        if self.backend == "kitty" and shutil.which("kitten"):
            try:
                # Must NOT redirect stdin/stdout when talking to controlling tty!
                tty = open("/dev/tty", "r+b", buffering=0)
                try:
                    res = subprocess.run(
                        ["kitten", "@", "set-font-size", str(pt)],
                        stdin=tty,
                        stdout=tty,
                        stderr=subprocess.DEVNULL,
                        timeout=0.4,
                        env=self._clean_env(),
                    )
                    ok = res.returncode == 0
                finally:
                    tty.close()
            except (OSError, subprocess.SubprocessError):
                ok = _write_kitty_dcs({"size": pt, "all": False, "increment_op": None})
        elif self.backend == "alacritty":
            ok = self._alacritty_set(pt)

        if ok:
            self.active = True
            self.current_pt = pt
            self._restored = False
        return ok

    def set_size(self, pt: float) -> bool:
        """Safe to call WHILE Textual is running in raw mode."""
        pt = round(max(self.MIN_PT, min(self.MAX_PT, float(pt))), 1)
        ok = False
        if self.backend == "kitty":
            if os.environ.get("KITTY_LISTEN_ON") and shutil.which("kitten"):
                try:
                    res = subprocess.run(
                        ["kitten", "@", "--no-response", "set-font-size", str(pt)],
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=0.3,
                        env=self._clean_env(),
                    )
                    ok = res.returncode == 0
                except (OSError, subprocess.SubprocessError):
                    ok = False
            if not ok:
                ok = _write_kitty_dcs({"size": pt, "all": False, "increment_op": None})
        elif self.backend == "alacritty":
            ok = self._alacritty_set(pt)

        if ok:
            self.active = True
            self.current_pt = pt
            self._restored = False
        return ok

    def _alacritty_set(self, pt: float) -> bool:
        sock = os.environ.get("ALACRITTY_SOCKET", "")
        win = os.environ.get("ALACRITTY_WINDOW_ID")
        cmd = ["alacritty", "msg", "-s", sock, "config"]
        if win:
            cmd += ["-w", win]
        cmd.append(f"font.size={pt}")
        try:
            res = subprocess.run(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=0.35,
                env=self._clean_env(),
            )
            return res.returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False

    def step(self, delta: float) -> bool:
        base = self.current_pt or 6.0
        return self.set_size(base + delta)

    def restore(self) -> None:
        if not self.active or self._restored:
            return
        self._restored = True
        if self.backend == "kitty":
            _write_kitty_dcs({"size": 0, "all": False, "increment_op": None})
            if os.environ.get("KITTY_LISTEN_ON") and shutil.which("kitten"):
                try:
                    subprocess.run(
                        ["kitten", "@", "--no-response", "set-font-size", "0"],
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=0.3,
                        env=self._clean_env(),
                    )
                except (OSError, subprocess.SubprocessError):
                    pass
        elif self.backend == "alacritty":
            sock = os.environ.get("ALACRITTY_SOCKET", "")
            win = os.environ.get("ALACRITTY_WINDOW_ID")
            cmd = ["alacritty", "msg", "-s", sock, "config"]
            if win:
                cmd += ["-w", win]
            cmd.append("--reset")
            try:
                subprocess.run(
                    cmd,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=0.35,
                    env=self._clean_env(),
                )
            except (OSError, subprocess.SubprocessError):
                pass


def spawn_hd_window(extra_args: list[str], font_size: float = 6.0) -> bool:
    """Spawn a dedicated micro-font Kitty/Alacritty window."""
    cmd_inner = [sys.executable, "-m", "src", *extra_args, "--font-size", str(font_size)]
    cwd = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("PYTHONHOME", "PYTHONPATH", "LD_LIBRARY_PATH")
    }
    env["TFVIMS_HD_WIN"] = "1"
    env["MUSIC_PLAYER_HD_WIN"] = "1"

    if shutil.which("kitty"):
        term_cmd = [
            "kitty",
            "--class", APP_ID,
            "--title", APP_NAME,
            "-o", "allow_remote_control=yes",
            "-o", f"font_size={font_size}",
            "-o", "window_padding_width=2",
            "--directory", cwd,
            *cmd_inner,
        ]
    elif shutil.which("alacritty"):
        term_cmd = [
            "alacritty",
            "--class", f"{APP_ID},{APP_ID}",
            "--title", APP_NAME,
            "-o", f"font.size={font_size}",
            "--working-directory", cwd,
            "-e", *cmd_inner,
        ]
    else:
        return False

    try:
        subprocess.Popen(
            term_cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            env=env,
        )
        return True
    except OSError:
        return False
