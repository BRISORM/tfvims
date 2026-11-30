"""Unit tests for time-synced karaoke lyrics, clock interpolation, and parsers."""

from __future__ import annotations

import gzip
import json
import os
import sys
import time
from types import SimpleNamespace

import pytest

from src import lyrics
from src.lyrics import (
    LyricsResult,
    PlaybackClock,
    active_line_index,
    fetch_synced_lyrics,
    load_offset_ms,
    normalize_query,
    parse_json3,
    parse_lrc,
    parse_vtt,
    save_offset_ms,
)


def test_lyrics_module_has_zero_textual_imports():
    assert "textual" not in sys.modules or "textual" not in lyrics.__dict__
    with open(lyrics.__file__, "r", encoding="utf-8") as fh:
        src = fh.read()
    assert "textual" not in src


def test_normalize_query_cleans_youtube_and_remix_noise():
    title, artist = normalize_query(
        "Blinding Lights (Official Music Video) [Lyrics] feat. Someone",
        "TheWeekndVEVO",
    )
    assert title == "Blinding Lights"
    assert artist == "TheWeeknd"

    t2, a2 = normalize_query("After Dark (slowed + reverb)", "Mr.Kitty - Topic")
    assert t2 == "After Dark"
    assert a2 == "Mr.Kitty"

    t3, a3 = normalize_query("Caramelldansen - nightcore speed up", "Artist ft. Guest")
    assert t3 == "Caramelldansen"
    assert a3 == "Artist"

    t4, a4 = normalize_query("Molchat Doma - Sudno [Official Audio]", "")
    assert t4 == "Sudno"
    assert a4 == "Molchat Doma"


def test_parse_lrc_multi_tag_fraction_and_offset():
    raw = """
[ar:Test Artist]
[offset:+500]
[01:05.500][00:12.25]Chorus line
[00:05.5]First line
[00:10]Second line
"""
    cues = parse_lrc(raw)
    assert len(cues) == 4
    assert cues[0] == (pytest.approx(6.0), "First line")
    assert cues[1] == (pytest.approx(10.5), "Second line")
    assert cues[2] == (pytest.approx(12.75), "Chorus line")
    assert cues[3] == (pytest.approx(66.0), "Chorus line")


def test_parse_lrc_negative_offset_clamps_to_zero():
    raw = "[offset:-2000]\n[00:01.00]Early line\n"
    cues = parse_lrc(raw)
    assert cues == [(0.0, "Early line")]


def test_parse_json3_deduplicates_rolling_and_filters_noise():
    payload = {
        "events": [
            {"tStartMs": 500, "segs": [{"utf8": "[Music]"}]},
            {"tStartMs": 1000, "segs": [{"utf8": "Hello"}]},
            {"tStartMs": 1500, "segs": [{"utf8": "Hello world"}]},
            {"tStartMs": 2000, "segs": [{"utf8": "Hello world"}]},
            {"tStartMs": 4000, "segs": [{"utf8": "[Applause]"}]},
            {"tStartMs": 5000, "segs": [{"utf8": "Next line\n"}, {"utf8": "continues"}]},
        ]
    }
    cues = parse_json3(payload)
    assert cues == [
        (1.0, "Hello world"),
        (5.0, "Next line continues"),
    ]


def test_parse_vtt_deduplicates_rolling_windows_and_strips_tags():
    raw = """WEBVTT
Kind: captions
Language: en

00:00:01.000 --> 00:00:03.000
<c>First</c> <00:00:01.500><c>line</c>

00:00:03.000 --> 00:00:05.000
First line
Second line

00:00:05.500 --> 00:00:07.000
[Music]

00:00:08.000 --> 00:00:10.000
Final line [Applause]
"""
    cues = parse_vtt(raw)
    assert cues == [
        (1.0, "First line"),
        (3.0, "Second line"),
        (8.0, "Final line"),
    ]


def test_playback_clock_rate_and_offset_interpolation(monkeypatch):
    t = 100.0
    monkeypatch.setattr(lyrics.time, "monotonic", lambda: t)

    clock = PlaybackClock()
    clock.sync(pos=10.0, speed=1.5, paused=False, buffering=False)

    t = 104.0
    assert clock.now() == pytest.approx(16.0)
    assert clock.now(offset_ms=-250) == pytest.approx(15.75)

    clock.sync(pos=20.0, speed=1.5, paused=True, buffering=False)
    t = 110.0
    assert clock.now(offset_ms=500) == pytest.approx(20.5)

    clock.sync(pos=20.0, speed=1.5, paused=False, buffering=True)
    t = 120.0
    assert clock.now() == pytest.approx(20.0)


def test_active_line_index_bisect():
    cues = [(2.0, "A"), (5.0, "B"), (10.0, "C")]
    assert active_line_index([], 5.0) == -1
    assert active_line_index(cues, 1.9) == -1
    assert active_line_index(cues, 2.0) == 0
    assert active_line_index(cues, 4.99) == 0
    assert active_line_index(cues, 5.0) == 1
    assert active_line_index(cues, 99.0) == 2


def test_fetch_synced_lyrics_rejects_plain_text_only_lrclib(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))

    def fake_http_get_json(url: str, timeout: float = 6.0):
        if "/api/get?" in url:
            return {
                "trackName": "Song",
                "artistName": "Artist",
                "plainLyrics": "Line one\nLine two\nNo timestamps here",
                "syncedLyrics": None,
                "instrumental": False,
            }
        if "/api/search?" in url:
            return [
                {
                    "trackName": "Song",
                    "artistName": "Artist",
                    "duration": 200,
                    "plainLyrics": "Still plain text only",
                    "syncedLyrics": "",
                }
            ]
        raise AssertionError(f"Unexpected URL: {url}")

    monkeypatch.setattr(lyrics, "_http_get_json", fake_http_get_json)

    res = fetch_synced_lyrics(
        url="https://soundcloud.com/artist/song",
        title="Song (Official Audio)",
        artist="Artist",
        duration=200.0,
        source_platform="SoundCloud",
    )
    assert res.source == "rejected_unsynced"
    assert res.lines == []
    assert "unsynced" in res.status_detail.lower()


def test_fetch_synced_lyrics_search_scoring_and_cache_ttl(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    calls = {"search": 0}

    def fake_http_get_json(url: str, timeout: float = 6.0):
        if "/api/get?" in url:
            return {}
        if "/api/search?" in url:
            calls["search"] += 1
            return [
                {
                    "trackName": "Track",
                    "artistName": "Artist",
                    "duration": 300,  # far duration delta
                    "syncedLyrics": "[00:01.00]Wrong version",
                },
                {
                    "trackName": "Track",
                    "artistName": "Artist",
                    "duration": 181,  # within 5s of 180
                    "syncedLyrics": "[00:02.00]Right version",
                },
            ]
        raise AssertionError(f"Unexpected URL: {url}")

    monkeypatch.setattr(lyrics, "_http_get_json", fake_http_get_json)

    res1 = fetch_synced_lyrics("https://example.com/1", "Track", "Artist", 180.0, "SoundCloud")
    assert res1.source == "lrclib"
    assert res1.lines == [(2.0, "Right version")]
    assert calls["search"] == 1

    # Second call hits disk cache without HTTP
    res2 = fetch_synced_lyrics("https://example.com/1", "Track", "Artist", 180.0, "SoundCloud")
    assert res2.lines == [(2.0, "Right version")]
    assert calls["search"] == 1


def test_fetch_synced_lyrics_negative_cache_expires_after_24h(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    url = "https://example.com/neg"
    stale = LyricsResult(
        lines=[],
        source="none",
        status_detail="none found",
        url=url,
        fetched_at=time.time() - (25 * 3600),
    )
    lyrics._save_cached_result(stale)

    def fake_http_get_json(req_url: str, timeout: float = 6.0):
        if "/api/get?" in req_url:
            return {"syncedLyrics": "[00:03.00]Now available"}
        return []

    monkeypatch.setattr(lyrics, "_http_get_json", fake_http_get_json)
    res = fetch_synced_lyrics(url, "Track", "Artist", 120.0, "SoundCloud")
    assert res.source == "lrclib"
    assert res.lines == [(3.0, "Now available")]


def test_fetch_synced_lyrics_youtube_caption_fallback(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))

    def fake_http_get_json(url: str, timeout: float = 6.0):
        if "lrclib.net" in url:
            return [] if "/api/search" in url else {}
        if url == "https://captions.example/sub.json3":
            return {"events": [{"tStartMs": 1500, "segs": [{"utf8": "YouTube line"}]}]}
        raise AssertionError(f"Unexpected URL: {url}")

    class FakeYDL:
        def __init__(self, opts):
            self.opts = opts

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def extract_info(self, url, download=False):
            assert download is False
            return {
                "subtitles": {"en": [{"ext": "json3", "url": "https://captions.example/sub.json3"}]},
                "automatic_captions": {},
            }

    monkeypatch.setattr(lyrics, "_http_get_json", fake_http_get_json)
    monkeypatch.setitem(sys.modules, "yt_dlp", SimpleNamespace(YoutubeDL=FakeYDL))

    res = fetch_synced_lyrics("https://youtube.com/watch?v=abc", "Song", "Artist", 180.0, "YouTube")
    assert res.source == "yt_sub"
    assert res.lines == [(1.5, "YouTube line")]


def test_offset_persistence_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    url = "https://youtube.com/watch?v=xyz"
    assert load_offset_ms(url) == 0

    save_offset_ms(url, -300)
    assert load_offset_ms(url) == -300

    save_offset_ms(url, 200)
    assert load_offset_ms(url) == 200

    save_offset_ms(url, 0)
    assert load_offset_ms(url) == 0
    saved = json.loads((tmp_path / "cfg" / "tfvims" / "lyrics_offsets.json").read_text(encoding="utf-8"))
    assert url not in saved


def test_http_get_decompresses_gzip(monkeypatch):
    seen_accept_encoding: list[str] = []

    class FakeResp:
        def __init__(self, payload: bytes, headers: dict[str, str]):
            self._payload = payload
            self.headers = headers
            self._done = False

        def read(self, n: int = -1) -> bytes:
            if self._done:
                return b""
            self._done = True
            return self._payload

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def fake_urlopen(req, timeout=6.0):
        seen_accept_encoding.append(req.get_header("Accept-encoding") or "")
        if req.full_url.endswith("/json"):
            data = gzip.compress(json.dumps({"ok": True, "text": "привет"}).encode("utf-8"))
            return FakeResp(data, {"Content-Encoding": "gzip"})
        data = gzip.compress("строка".encode("utf-8"))
        return FakeResp(data, {})

    monkeypatch.setattr(lyrics, "urlopen", fake_urlopen)
    assert lyrics._http_get_json("https://example.com/json") == {"ok": True, "text": "привет"}
    assert lyrics._http_get_text("https://example.com/text") == "строка"
    assert seen_accept_encoding == ["gzip", "gzip"]


def test_fetch_synced_lyrics_lowercase_youtube_fallback_on_timeout(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))

    def fake_http_get_json(url: str, timeout: float = 6.0):
        if "lrclib.net" in url:
            raise TimeoutError("The read operation timed out")
        if url == "https://captions.example/ru.json3":
            return {"events": [{"tStartMs": 2000, "segs": [{"utf8": "Строка из субтитров"}]}]}
        raise AssertionError(f"Unexpected URL: {url}")

    class FakeYDL:
        def __init__(self, opts):
            self.opts = opts

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def extract_info(self, url, download=False):
            return {
                "subtitles": {},
                "automatic_captions": {
                    "en": [{"ext": "json3", "url": "https://captions.example/en.json3"}],
                    "ru-orig": [{"ext": "json3", "url": "https://captions.example/ru.json3"}],
                },
            }

    monkeypatch.setattr(lyrics, "_http_get_json", fake_http_get_json)
    monkeypatch.setitem(sys.modules, "yt_dlp", SimpleNamespace(YoutubeDL=FakeYDL))

    res = fetch_synced_lyrics(
        "https://www.youtube.com/watch?v=test123",
        "Song",
        "Artist - Topic",
        180.0,
        "youtube",
    )
    assert res.source == "yt_auto"
    assert res.lines == [(2.0, "Строка из субтитров")]


def test_error_result_is_never_cached_and_stale_error_cache_is_ignored(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    url = "https://www.youtube.com/watch?v=errtest"

    err_res = LyricsResult(
        lines=[],
        source="error",
        status_detail="error: The read operation timed out",
        url=url,
        fetched_at=time.time(),
    )
    lyrics._save_cached_result(err_res)
    cache_path = lyrics._cache_path_for(url)
    assert not os.path.exists(cache_path)

    # Even if an old error file exists on disk from a previous version, _load_cached_result ignores it.
    lyrics._atomic_write_json(
        cache_path,
        {
            "url": url,
            "source": "error",
            "status_detail": "error: The read operation timed out",
            "fetched_at": time.time(),
            "lines": [],
        },
    )
    assert lyrics._load_cached_result(url) is None


def test_pick_caption_track_prefers_orig_over_en():
    tracks = {
        "en": [{"ext": "json3", "url": "https://example.com/en.json3"}],
        "ru-orig": [{"ext": "json3", "url": "https://example.com/ru-orig.json3"}],
        "de": [{"ext": "json3", "url": "https://example.com/de.json3"}],
    }
    assert lyrics._pick_caption_track(tracks) == ("json3", "https://example.com/ru-orig.json3")


def test_normalize_soundcloud_uncensored_translit_and_slug():
    t1, a1 = normalize_query("Перемотка - Здравствуй (Peremotka — Zdravstvui)", "Перемотка / Peremotka")
    assert a1 == "Перемотка"
    assert lyrics._strip_trailing_parens(t1) == "Здравствуй"

    t2, a2 = normalize_query("Psiblades (без цензуры) [uncensored]", "tiltedz")
    assert t2 == "Psiblades"
    assert a2 == "tiltedz"

    t3, a3 = normalize_query("sleep-mode-prod-cry-4-me-2", "")
    assert t3 == "sleep mode"
    assert a3 == ""


def test_soundcloud_reupload_falls_back_to_title_only_and_partial_gzip_recovery(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))

    # Simulate DPI timeout mid-stream on gzip search array after first object
    partial_gz = gzip.compress(
        (
            json.dumps(
                [
                    {
                        "trackName": "psiblades",
                        "artistName": "shadowraze",
                        "duration": 132.0,
                        "syncedLyrics": "[00:05.91] Babyswishh",
                    },
                    {
                        "trackName": "psiblades",
                        "artistName": "other",
                        "duration": 90.0,
                        "syncedLyrics": "[00:01.00] Other",
                    },
                ]
            )[:-15]
        ).encode("utf-8")
    )

    class TruncatedResp:
        def __init__(self, payload: bytes, empty_json: bool = False):
            self._chunks = [payload, b""] if not empty_json else [gzip.compress(b"[]"), b""]
            self._idx = 0
            self.headers = {"Content-Encoding": "gzip"}

        def read(self, n: int = -1) -> bytes:
            if self._idx == 0:
                self._idx += 1
                return self._chunks[0]
            if len(self._chunks) > 1 and self._chunks[0] == partial_gz:
                raise TimeoutError("The read operation timed out")
            return b""

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def fake_urlopen(req, timeout=6.0):
        u = req.full_url
        if "artist_name=tiltedz" in u:
            return TruncatedResp(b"", empty_json=True)
        if "/api/search?track_name=Psiblades" in u:
            return TruncatedResp(partial_gz, empty_json=False)
        raise AssertionError(f"Unexpected URL: {u}")

    monkeypatch.setattr(lyrics, "urlopen", fake_urlopen)

    res = fetch_synced_lyrics(
        "https://soundcloud.com/user-4031905/psiblades",
        "Psiblades (без цензуры)",
        "tiltedz",
        148.8,
        "SoundCloud",
    )
    assert res.source == "lrclib"
    assert res.lines == [(5.91, "Babyswishh")]
