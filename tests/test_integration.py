"""End-to-end integration tests: Textual pilot, CLI, and isolated D-Bus MPRIS2."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from typing import Any

from PIL import Image
import pytest

from src import app as app_mod
from src.dsp_panel import AudioFxPanel, ParamSlider
from src.lyrics import LyricsResult
from src.lyrics_view import LyricsView, LyricTicker
from src.models import Track
from src.paths import state_path
from src.visuals import import_custom_cover
from src.widgets import Cover


@pytest.fixture(autouse=True)
def isolated_xdg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    cfg = tmp_path / "config"
    cache = tmp_path / "cache"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(cfg))
    monkeypatch.setenv("XDG_CACHE_HOME", str(cache))
    return tmp_path


class FakeMPV:
    """In-memory stub for MPVController (never spawns mpv)."""

    def __init__(self, **kwargs: Any) -> None:
        self.seek_calls: list[tuple[float, bool]] = []
        self.speed_calls: list[float] = []
        self.pitch_calls: list[bool] = []
        self.af_calls: list[str] = []
        self.play_calls: list[str] = []
        self.volume_calls: list[int] = []
        self.loop_file_calls: list[bool] = []

    @property
    def alive(self) -> bool:
        return True

    def play(self, url: str) -> None:
        self.play_calls.append(url)

    def set_pause(self, paused: bool) -> None:
        pass

    def set_loop_file(self, enabled: bool) -> None:
        self.loop_file_calls.append(bool(enabled))

    def seek(self, seconds: float, absolute: bool = False) -> None:
        self.seek_calls.append((float(seconds), bool(absolute)))

    def set_volume(self, value: int) -> None:
        self.volume_calls.append(int(value))

    def set_speed(self, speed: float) -> None:
        self.speed_calls.append(float(speed))

    def set_pitch_correction(self, enabled: bool) -> None:
        self.pitch_calls.append(bool(enabled))

    def set_af(self, chain: str) -> dict:
        self.af_calls.append(chain)
        return {"error": "success"}

    def af_command(self, label: str, cmd: str, arg: str) -> None:
        pass

    def stop(self) -> None:
        pass

    def quit(self) -> None:
        pass


class FakeCava:
    def __init__(self, bars: int = 128, framerate: int = 60) -> None:
        self.bars = bars
        self.framerate = framerate
        self.frame: list[float] = []
        self.alive = False

    def start(self) -> bool:
        self.alive = True
        return True

    def stop(self) -> None:
        self.alive = False


@pytest.fixture
def patch_backends(monkeypatch: pytest.MonkeyPatch) -> list[FakeMPV]:
    created: list[FakeMPV] = []

    def make_mpv(**kwargs: Any) -> FakeMPV:
        inst = FakeMPV(**kwargs)
        created.append(inst)
        return inst

    monkeypatch.setattr(app_mod, "MPVController", make_mpv)
    monkeypatch.setattr(app_mod, "Cava", FakeCava)
    return created


@pytest.mark.asyncio
async def test_tui_tabs_colhead_and_transparency(patch_backends: list[FakeMPV]) -> None:
    app = app_mod.MusicApp(client_id=None, viz=False, cover=True, mpris=False)
    async with app.run_test(size=(120, 40)) as pilot:
        assert app.ansi_color is True
        assert "background: ansi_default" in app.CSS
        assert app.screen.styles.background.a == 0 or app.screen.styles.background.ansi == -1

        switcher = app.query_one("#switcher")
        colhead = app.query_one("#colhead")
        lyrics_view = app.query_one("#pane-lyrics", LyricsView)
        fx_panel = app.query_one("#pane-fx", AudioFxPanel)
        ticker = app.query_one("#lyric-ticker", LyricTicker)

        for w in (switcher, lyrics_view, fx_panel, ticker):
            assert w.styles.background.a == 0

        for key in ("1", "2", "3", "4"):
            await pilot.press(key)
            await pilot.pause()
            assert switcher.current == "pane-list"
            assert colhead.display is True

        await pilot.press("5")
        await pilot.pause()
        assert switcher.current == "pane-lyrics"
        assert colhead.display is False

        await pilot.press("6")
        await pilot.pause()
        assert switcher.current == "pane-fx"
        assert colhead.display is False


@pytest.mark.asyncio
async def test_fx_slider_keys_do_not_trigger_seek(patch_backends: list[FakeMPV]) -> None:
    app = app_mod.MusicApp(client_id=None, viz=False, cover=False, mpris=False)
    async with app.run_test(size=(120, 40)) as pilot:
        mpv = patch_backends[0]
        await pilot.press("6")
        await pilot.pause()

        slider = app.query_one("#fx-eq-0", ParamSlider)
        assert app.focused is slider
        assert slider.value == pytest.approx(0.0)

        mpv.seek_calls.clear()
        await pilot.press("right", "right", "left")
        await pilot.pause()

        assert slider.value == pytest.approx(0.5)
        assert mpv.seek_calls == []


@pytest.mark.asyncio
async def test_fps_toggle_persists_and_dsp_bypass_updates_status(patch_backends: list[FakeMPV]) -> None:
    app = app_mod.MusicApp(client_id=None, viz=False, cover=False, mpris=False)
    async with app.run_test(size=(120, 40)) as pilot:
        assert app.fps == 60
        await pilot.press("F")
        await pilot.pause()
        assert app.fps == 24

        await pilot.press("x")
        await pilot.pause()
        assert app.dsp.bypass is True
        assert app.query_one("#fx-bypass-btn").active is True
        status_text = str(app.query_one("#status").render())
        assert "dsp:bypass" in status_text

    saved = json.loads(Path(state_path()).read_text(encoding="utf-8"))
    assert saved["fps"] == 24
    assert saved["dsp"]["bypass"] is True


@pytest.mark.asyncio
async def test_custom_gif_cover_toggle_and_frame_advance(
    tmp_path: Path, patch_backends: list[FakeMPV]
) -> None:
    gif_path = tmp_path / "loop.gif"
    f0 = Image.new("RGBA", (32, 32), (255, 0, 0, 255))
    f1 = Image.new("RGBA", (32, 32), (0, 255, 0, 255))
    f2 = Image.new("RGBA", (32, 32), (0, 0, 255, 255))
    f0.save(gif_path, save_all=True, append_images=[f1, f2], duration=[50, 50, 50], loop=0)

    import_custom_cover(str(gif_path))

    track = Track(
        webpage_url="https://example.com/t1",
        title="Track One",
        artist="Artist",
        duration=120.0,
        thumbnail="https://example.com/orig.jpg",
        source="YouTube",
    )

    app = app_mod.MusicApp(client_id=None, viz=False, cover=True, mpris=False)
    async with app.run_test(size=(120, 40)) as pilot:
        app.current = track
        await pilot.press("c")
        await app.workers.wait_for_complete()
        await pilot.pause()

        cov = app.query_one("#cover", Cover)
        assert app.custom_cover_enabled is True
        assert cov._asset is not None
        assert len(cov._asset.frames) == 3
        assert cov._frame_idx == 0

        cov.step(playing=True, dt=0.06)
        assert cov._frame_idx == 1
        assert track.thumbnail == "https://example.com/orig.jpg"


@pytest.mark.asyncio
async def test_lyrics_highlight_offset_nudge_and_click_seek(patch_backends: list[FakeMPV]) -> None:
    track = Track(
        webpage_url="https://example.com/song",
        title="Song",
        artist="Artist",
        duration=120.0,
        source="SoundCloud",
    )
    res = LyricsResult(
        lines=[(1.0, "Line one"), (4.0, "Line two"), (12.5, "Line three")],
        source="lrclib",
        status_detail="synced: lrclib",
        url=track.webpage_url,
        fetched_at=1000.0,
    )

    app = app_mod.MusicApp(client_id=None, viz=False, cover=False, mpris=False)
    async with app.run_test(size=(120, 40)) as pilot:
        mpv = patch_backends[0]
        app.current = track
        app.paused = False
        app.buffering = False
        app._on_lyrics_loaded(app._lyrics_gen, track.webpage_url, res)
        app.clock.sync(pos=5.0, speed=1.0, paused=False, buffering=False)
        app._frame_tick()
        await pilot.pause()

        lyrics_view = app.query_one("#pane-lyrics", LyricsView)
        ticker = app.query_one("#lyric-ticker", LyricTicker)
        assert ticker.display is True
        assert lyrics_view._scroll.active_idx == 1
        assert ticker._active_idx == 1

        await pilot.press("comma")
        await pilot.pause()
        assert app._lyrics_offset_ms == -100

        await pilot.press("full_stop")
        await pilot.pause()
        assert app._lyrics_offset_ms == 0

        mpv.seek_calls.clear()
        lyrics_view.post_message(LyricsView.SeekTo(12.5))
        await pilot.pause()
        assert (12.5, True) in mpv.seek_calls


def test_cli_help_lists_fps_and_custom_cover() -> None:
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
    assert "--fps" in res.stdout
    assert "--custom-cover" in res.stdout
    assert "--update" in res.stdout


@pytest.mark.skipif(
    shutil.which("dbus-run-session") is None or shutil.which("playerctl") is None,
    reason="dbus-run-session or playerctl not installed",
)
def test_mpris_dbus_run_session_metadata_and_writable_rate() -> None:
    script = """
import asyncio, subprocess
from dbus_fast import BusType, Variant
from dbus_fast.aio import MessageBus
from src.models import Track
from src.mpris import MprisServer

class DummyApp:
    def __init__(self):
        self.current = Track("https://example.com/x", "Rate Song", "Rate Artist", 180.0, source="YouTube")
        self.queue = [self.current]
        self.index = 0
        self.dur = 180.0
        self.pos = 12.0
        self.paused = False
        self.volume = 80
        self.shuffle = False
        self.repeat = 0
        self.speed = 1.0
        self.speed_updates = []
    def set_playback_speed(self, val):
        self.speed = float(val)
        self.speed_updates.append(self.speed)
    def _ui_tick(self): pass
    def exit(self): pass

async def main():
    app = DummyApp()
    srv = MprisServer(app, enabled=True)
    ok = await srv.start()
    assert ok, "MprisServer failed to start"
    try:
        proc = await asyncio.create_subprocess_exec(
            "playerctl", "-p", "tfvims", "metadata",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        out_b, err_b = await asyncio.wait_for(proc.communicate(), timeout=5.0)
        assert proc.returncode == 0, err_b.decode()
        meta = out_b.decode()
        assert "Rate Song" in meta
        assert "Rate Artist" in meta

        bus = await MessageBus(bus_type=BusType.SESSION).connect()
        intro = await bus.introspect(srv.bus_name, "/org/mpris/MediaPlayer2")
        proxy = bus.get_proxy_object(srv.bus_name, "/org/mpris/MediaPlayer2", intro)
        props = proxy.get_interface("org.freedesktop.DBus.Properties")
        await props.call_set("org.mpris.MediaPlayer2.Player", "Rate", Variant("d", 0.85))
        await asyncio.sleep(0.05)
        assert abs(app.speed - 0.85) < 1e-6
        assert app.speed_updates == [0.85]
        rate_var = await props.call_get("org.mpris.MediaPlayer2.Player", "Rate")
        assert abs(rate_var.value - 0.85) < 1e-6
        bus.disconnect()
    finally:
        srv.close()

asyncio.run(main())
"""
    env = dict(os.environ)
    for k in ("PYTHONHOME", "PYTHONPATH", "LD_LIBRARY_PATH"):
        env.pop(k, None)
    res = subprocess.run(
        ["dbus-run-session", "--", sys.executable, "-c", script],
        cwd="/home/brisorm/music-player",
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert res.returncode == 0, f"stderr: {res.stderr}\nstdout: {res.stdout}"


@pytest.mark.asyncio
async def test_repeat_one_toggles_mpv_loop_file_and_resyncs_on_wrap(patch_backends: list[FakeMPV]) -> None:
    app = app_mod.MusicApp(client_id=None, viz=False, cover=False, mpris=False)
    async with app.run_test(size=(120, 40)) as pilot:
        mpv = patch_backends[0]
        assert mpv.loop_file_calls[-1] is False

        await pilot.press("r")  # rep:all
        await pilot.pause()
        assert app.repeat == 1
        assert mpv.loop_file_calls[-1] is False

        await pilot.press("r")  # rep:one
        await pilot.pause()
        assert app.repeat == 2
        assert mpv.loop_file_calls[-1] is True

        app.paused = False
        app._rpc_dirty = False
        app._on_property("time-pos", 60.0)
        assert app._last_time_pos == pytest.approx(60.0)
        assert app._rpc_dirty is False

        # Native mpv loop-file=inf wraps position back to ~0.1s without EOF stall
        app._on_property("time-pos", 0.1)
        assert app.pos == pytest.approx(0.1)
        assert app._rpc_dirty is True
        assert app.clock.anchor_pos == pytest.approx(0.1)

        await pilot.press("r")  # rep:off
        await pilot.pause()
        assert app.repeat == 0
        assert mpv.loop_file_calls[-1] is False

    saved = json.loads(Path(state_path()).read_text(encoding="utf-8"))
    assert saved["repeat"] == 0


@pytest.mark.skipif(shutil.which("mpv") is None, reason="mpv not installed")
def test_mpv_headless_native_loop_file_inf_without_eof_stall() -> None:
    import time
    from src.mpv import MPVController

    events: list[tuple[str, dict]] = []
    positions: list[float] = []
    ctrl = MPVController(
        on_property=lambda k, v: positions.append(float(v)) if (k == "time-pos" and isinstance(v, (int, float))) else None,
        on_event=lambda e, d: events.append((e, d)),
    )
    try:
        ctrl.send(["set_property", "ao", "null"])
        ctrl.set_loop_file(True)
        ctrl.play("av://lavfi:sine=frequency=440:duration=0.4")
        deadline = time.monotonic() + 3.0
        seeks = 0
        while time.monotonic() < deadline:
            seeks = sum(1 for e, _ in events if e == "seek")
            if seeks >= 2:
                break
            time.sleep(0.05)
        assert seeks >= 2, f"events={events} positions={positions}"
        assert not any(e == "end-file" and d.get("reason") == "eof" for e, d in events)
    finally:
        ctrl.quit()
