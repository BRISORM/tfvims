"""Metadata resolution and search via yt-dlp (flat, fast, no downloads)."""

from __future__ import annotations

import re
from typing import List, Optional

import yt_dlp

from .models import Track

_BASE = {
    "quiet": True,
    "no_warnings": True,
    "skip_download": True,
    "extract_flat": True,
    "nocheckcertificate": True,
}

_YT_ID = re.compile(r"(?:v=|youtu\.be/|/shorts/|/embed/)([A-Za-z0-9_-]{11})")


def _source(key: str | None, url: str = "") -> str:
    key = f"{key or ''} {url}".lower()
    if "youtu" in key:
        return "YouTube"
    if "soundcloud" in key:
        return "SoundCloud"
    return "unknown"


def _thumb(info: dict) -> str:
    if info.get("thumbnail"):
        return info["thumbnail"]
    thumbs = info.get("thumbnails") or []
    for t in reversed(thumbs):
        if isinstance(t, dict) and t.get("url"):
            return t["url"]
    return ""


def _to_track(info: dict, fallback_url: str = "") -> Track:
    url = info.get("webpage_url") or info.get("url") or fallback_url or ""
    source = _source(info.get("extractor_key") or info.get("ie_key"), url)
    if source == "YouTube" and info.get("id") and "youtu" not in url:
        url = f"https://www.youtube.com/watch?v={info['id']}"
    thumb = _thumb(info)
    if not thumb and source == "YouTube":
        m = _YT_ID.search(url)
        if m:
            thumb = f"https://i.ytimg.com/vi/{m.group(1)}/hqdefault.jpg"
    elif thumb and "sndcdn.com" in thumb:
        thumb = re.sub(r"-(large|t\d+x\d+|small|badge|tiny|mini)\.", "-t500x500.", thumb)
    artist = (
        info.get("artist")
        or info.get("uploader")
        or info.get("channel")
        or info.get("uploader_name")
        or ""
    )
    return Track(
        webpage_url=url,
        title=info.get("title") or url.rstrip("/").rsplit("/", 1)[-1] or "Unknown",
        artist=artist,
        duration=float(info.get("duration") or 0.0),
        source=source,
        thumbnail=thumb,
    )


def resolve_url(url: str, limit: int = 500) -> tuple[str, List[Track]]:
    """Resolve a URL into ``(title, tracks)``.

    Works for single videos/tracks, YouTube playlists/channels and SoundCloud
    sets/users/likes.
    """
    opts = dict(_BASE, playlistend=limit)
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=False)
    if not info:
        return "", []
    entries = info.get("entries")
    if entries is None:
        track = _to_track(info, url)
        return track.title, [track]
    tracks = [_to_track(e) for e in entries if e]
    return info.get("title") or "", [t for t in tracks if t.webpage_url]


def search(query: str, source: str = "youtube", limit: int = 25) -> List[Track]:
    """Search YouTube or SoundCloud and return a list of Tracks."""
    prefix = "ytsearch" if source == "youtube" else "scsearch"
    with yt_dlp.YoutubeDL(dict(_BASE, noplaylist=True)) as ydl:
        info = ydl.extract_info(f"{prefix}{limit}:{query}", download=False)
    return [_to_track(e) for e in (info or {}).get("entries") or [] if e]


def thumbnail_for(track: Track) -> Optional[str]:
    """Best thumbnail URL for a track (may hit the network)."""
    m = _YT_ID.search(track.webpage_url)
    if m:
        return f"https://i.ytimg.com/vi/{m.group(1)}/hqdefault.jpg"
    thumb = track.thumbnail
    if not thumb:
        try:
            with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True, "skip_download": True}) as ydl:
                info = ydl.extract_info(track.webpage_url, download=False, process=False)
            thumb = _thumb(info or {})
        except Exception:  # noqa: BLE001
            return None
    if thumb and "sndcdn.com" in thumb:
        thumb = re.sub(r"-(large|t\d+x\d+|small|badge|tiny|mini)\.", "-t500x500.", thumb)
    return thumb or None
