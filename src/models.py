"""Shared data models."""

from __future__ import annotations

from dataclasses import dataclass


def fmt_time(seconds: float | int | None) -> str:
    """Format a duration in seconds as ``m:ss`` or ``h:mm:ss``."""
    if seconds is None or seconds < 0:
        return "--:--"
    seconds = int(seconds)
    hours, rem = divmod(seconds, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


@dataclass
class Track:
    """A single playable track.

    ``webpage_url`` is the original URL (YouTube / SoundCloud). mpv streams it
    directly via its bundled yt-dlp hook, so we never need a raw stream URL.
    """

    webpage_url: str
    title: str
    artist: str = ""
    duration: float = 0.0
    source: str = "unknown"  # "YouTube" / "SoundCloud" / ...
    thumbnail: str = ""

    @property
    def label(self) -> str:
        if self.artist:
            return f"{self.artist} — {self.title}"
        return self.title
