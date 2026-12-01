"""Tests for 60-FPS dt-normalized typewriter, wipe reveal, and pulse animations."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from src import app as app_mod
from src.lyrics import LyricsResult
from src.lyrics_view import LyricsView, LyricTicker
from src.models import Track
from src.widgets import InfoPanel, SeekBar, TrackBanner


@pytest.fixture(autouse=True)
def isolated_xdg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    return tmp_path


class FakeMPV:
    alive = True

    def __init__(self, **kw: Any) -> None:
        pass

    def play(self, url: str) -> None:
        pass

    def set_speed(self, v: float) -> None:
        pass

    def set_pitch_correction(self, v: bool) -> None:
        pass

    def set_loop_file(self, enabled: bool) -> None:
        pass

    def set_af(self, chain: str) -> dict:
        return {"error": "success"}

    def stop(self) -> None:
        pass

    def quit(self) -> None:
        pass


@pytest.fixture
def patch_mpv(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(app_mod, "MPVController", FakeMPV)


@pytest.mark.asyncio
async def test_lyrics_and_ticker_typewriter_and_default_sweep(patch_mpv: None) -> None:
    track = Track("https://example.com/1", "Test Track", "Artist", 60.0, source="SoundCloud")
    res = LyricsResult(
        lines=[(0.0, "Hello animated karaoke line"), (10.0, "Second lyric line")],
        source="lrclib",
        status_detail="synced: lrclib",
        url=track.webpage_url,
        fetched_at=100.0,
    )

    app = app_mod.MusicApp(client_id=None, viz=False, cover=False, mpris=False, kitty_ui=False)
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.press("5")
        await pilot.pause()

        app.current = track
        app._on_lyrics_loaded(app._lyrics_gen, track.webpage_url, res)

        lv = app.query_one("#pane-lyrics", LyricsView)
        ticker = app.query_one("#lyric-ticker", LyricTicker)

        # Trigger activation on line 0 at pos=0.2s -> typewriter starts with cursor block
        lv.update_position(0.2)
        ticker.update_position(0.2)
        lv.step(0.05)
        ticker.step(0.05)

        line0 = lv._scroll.render_line(0).text
        assert "› " in line0
        assert "▌" in line0
        assert "Hell" in line0
        assert "karaoke line" not in line0

        ticker_mid = ticker.render().plain
        assert ticker_mid.startswith(("♪ ", "♫ "))
        assert "▌" in ticker_mid

        # Advance until reveal completes -> full text + active karaoke framing
        for _ in range(10):
            lv.step(0.06)
            ticker.step(0.06)

        line0_done = lv._scroll.render_line(0).text
        assert "▌" not in line0_done
        assert "› Hello animated karaoke line ‹" in line0_done
        assert "▌" not in ticker.render().plain
        assert "Hello animated karaoke line" in ticker.render().plain


@pytest.mark.asyncio
async def test_banner_wipe_infopanel_typewriter_and_seekbar_pulse(patch_mpv: None) -> None:
    track = Track("https://example.com/2", "Cyberpunk Dreams", "Synth Artist", 90.0, source="SoundCloud")
    app = app_mod.MusicApp(client_id=None, viz=False, cover=False, mpris=False)
    async with app.run_test(size=(120, 40)) as pilot:
        banner = app.query_one("#banner", TrackBanner)
        info = app.query_one("#info", InfoPanel)
        seek = app.query_one("#seek", SeekBar)

        app.current = track
        banner.step(True, 0.016)
        info.step(0.016)
        assert banner._reveal == 0.0
        assert info._reveal == 0.0

        info.step(0.08)
        mid_info = info.render().plain
        assert "▌" in mid_info
        assert "Cyberpunk Dreams" not in mid_info

        for _ in range(12):
            banner.step(True, 0.06)
            info.step(0.06)
        assert banner._reveal == pytest.approx(1.0)
        assert info._reveal == pytest.approx(1.0)
        assert "Cyberpunk Dreams" in info.render().plain
        assert "▌" not in info.render().plain

        seek.set_pos(20.0, 90.0)
        assert seek._pulse_idx == 0
        seek.step(True, 0.1)
        seek.step(True, 0.1)
        seek.step(True, 0.1)
        assert seek._pulse_idx == 1
        assert "»" in seek.render().plain
