"""Unit and pilot tests for experimental --kitty-ui micro-ASCII Kitty Graphics mode."""

from __future__ import annotations

import io
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from PIL import Image
import pytest

from src import app as app_mod
from src import kitty_gfx
from src.kitty_gfx import KittyGraphicsController, render_micro_ascii_png


@pytest.fixture(autouse=True)
def isolated_xdg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    return tmp_path


def test_kitty_gfx_has_zero_textual_imports() -> None:
    src = Path(kitty_gfx.__file__).read_text(encoding="utf-8")
    assert "textual" not in src


@pytest.mark.parametrize("art_mode", ["ascii", "braille", "blocks", "hd"])
def test_render_micro_ascii_png_produces_transparent_rgba(art_mode: str) -> None:
    img = Image.new("RGB", (64, 64), (220, 90, 60))
    png = render_micro_ascii_png(img, cols=40, rows=20, art_mode=art_mode, cell_px=(9, 18))
    assert png.startswith(b"\x89PNG\r\n\x1a\n")

    decoded = Image.open(io.BytesIO(png))
    assert decoded.mode == "RGBA"
    assert decoded.size == (360, 360)
    # Non-transparent pixels should exist for every mode on a bright image.
    alpha_extrema = decoded.getchannel("A").getextrema()
    assert alpha_extrema[1] > 0


def test_kitty_graphics_controller_display_and_clear_protocol(monkeypatch: pytest.MonkeyPatch) -> None:
    written: list[bytes] = []
    ctrl = KittyGraphicsController(image_id=777)
    monkeypatch.setattr(ctrl, "_write_tty", lambda data: written.append(data) or True)

    payload = b"\x89PNG\r\n\x1a\n" + b"A" * 5000  # forces >1 base64 chunk
    assert ctrl.display_png(payload, col=2, row=3, cols=30, rows=16) is True
    assert len(written) == 1
    out = written[0]
    assert out.startswith(b"\x1b7\x1b[4;3H\x1b_Ga=T,f=100,i=777,p=1,c=30,r=16,C=1,q=2,m=1;")
    assert b"\x1b_Gm=0;" in out
    assert out.endswith(b"\x1b\\\x1b8")

    assert ctrl.clear() is True
    assert written[-1] == b"\x1b_Ga=d,d=I,i=777,q=2\x1b\\"
    # Second clear when not visible is a no-op unless force=True
    assert ctrl.clear() is False


def test_cli_help_lists_kitty_ui() -> None:
    env = dict(os.environ)
    for k in ("PYTHONHOME", "PYTHONPATH", "LD_LIBRARY_PATH"):
        env.pop(k, None)
    res = subprocess.run(
        [sys.executable, "-m", "src", "--help"],
        cwd="/home/brisorm/music-player",
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert res.returncode == 0
    assert "--kitty-ui" in res.stdout


@pytest.mark.asyncio
async def test_music_app_kitty_ui_headless_pilot(monkeypatch: pytest.MonkeyPatch) -> None:
    class FakeMPV:
        alive = True

        def __init__(self, **kw: Any) -> None:
            pass

        def set_speed(self, v: float) -> None:
            pass

        def set_pitch_correction(self, v: bool) -> None:
            pass

        def set_loop_file(self, enabled: bool) -> None:
            pass

        def set_af(self, chain: str) -> dict:
            return {"error": "success"}

        def quit(self) -> None:
            pass

    monkeypatch.setattr(app_mod, "MPVController", FakeMPV)
    monkeypatch.delenv("KITTY_PID", raising=False)
    monkeypatch.delenv("KITTY_WINDOW_ID", raising=False)

    app = app_mod.MusicApp(client_id=None, viz=False, cover=True, mpris=False, kitty_ui=True)
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        assert app.kitty_ui is True
        assert app.kitty_gfx is None
        assert "-kitty-ui" in app.screen.classes
        status_text = str(app.query_one("#status").render())
        assert "ui:kitty" in status_text
