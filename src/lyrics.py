"""Pure-Python time-synced karaoke lyrics: normalization, parsers, cache, and clock."""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass, field
from difflib import SequenceMatcher
import gzip
import hashlib
import html
from http.client import IncompleteRead
import json
import os
import re
import time
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
import zlib

from .paths import lyrics_cache_dir, lyrics_offsets_path

LyricLine = tuple[float, str]

USER_AGENT = "TFVIMS-player/0.2"
HTTP_TIMEOUT_S = 6.0
NEGATIVE_CACHE_TTL_S = 24 * 3600

_NEGATIVE_SOURCES = frozenset({"none", "rejected_unsynced"})


@dataclass
class LyricsResult:
    """Result of a synced-lyrics lookup."""

    lines: list[LyricLine] = field(default_factory=list)
    source: str = "none"  # lrclib | yt_sub | yt_auto | rejected_unsynced | instrumental | none | error
    status_detail: str = ""
    url: str = ""
    fetched_at: float = 0.0


class PlaybackClock:
    """Rate-aware monotonic media clock for smooth 24/60 Hz karaoke sync."""

    def __init__(self) -> None:
        self.anchor_pos: float = 0.0
        self.anchor_mono: float = time.monotonic()
        self.speed: float = 1.0
        self.paused: bool = True
        self.buffering: bool = False

    def sync(
        self,
        pos: float,
        speed: float = 1.0,
        paused: bool = False,
        buffering: bool = False,
    ) -> None:
        """Anchor the clock to a fresh player position and playback state."""
        self.anchor_pos = float(pos)
        self.anchor_mono = time.monotonic()
        self.speed = float(speed)
        self.paused = bool(paused)
        self.buffering = bool(buffering)

    def now(self, offset_ms: int = 0) -> float:
        """Return the interpolated media position in seconds plus manual offset."""
        elapsed = 0.0 if (self.paused or self.buffering) else (time.monotonic() - self.anchor_mono) * self.speed
        return self.anchor_pos + elapsed + (offset_ms / 1000.0)


def active_line_index(lines: list[LyricLine], pos: float) -> int:
    """Return the active lyric line index at ``pos`` seconds, or -1 if before first cue."""
    if not lines:
        return -1
    idx = bisect_right(lines, pos, key=lambda item: item[0])
    return idx - 1


# -- query normalization -------------------------------------------------------

_TOPIC_RE = re.compile(r"\s*-\s*topic\b", re.IGNORECASE)
_VEVO_RE = re.compile(r"(?:\s+vevo\b|vevo$)", re.IGNORECASE)

_BRACKET_NOISE_RE = re.compile(
    r"\s*[\(\[]"
    r"(?:official\s*(?:music\s*)?(?:video|audio|lyric\w*|visualizer|mv)|"
    r"lyrics?|lyric\s*video|audio|hd|4k|hq|mv|clip|explicit|clean(?:\s*version)?|"
    r"uncensored|dirty|full(?:\s*version)?|original(?:\s*mix)?|"
    r"без\s*цензуры|полная\s*версия|оригинал|"
    r"prod\.?\s*[^\)\]]*|"
    r"(?:slowed\s*(?:[+&/]|and)?\s*reverb|slowed|reverb|nightcore|speed\s*up|sped\s*up|bass\s*boost(?:ed)?)|"
    r"(?:feat\.?|ft\.?|featuring)\s+[^\)\]]+)"
    r"[\)\]]",
    re.IGNORECASE,
)

_TRAILING_FEAT_RE = re.compile(
    r"\s+(?:feat\.?|ft\.?|featuring)\s+.+$",
    re.IGNORECASE,
)

_TRAILING_PAREN_RE = re.compile(r"(?:\s*[\(\[][^\)\]]{2,80}[\)\]])+\s*$")

_SPEED_MOD_RE = re.compile(
    r"(?:\s*[-|/~•]\s*|\s+)(?:slowed\s*(?:[+&/]|and)\s*reverb|slowed\s*\+\s*reverb|"
    r"nightcore|speed\s*up|sped\s*up|uncensored|без\s*цензуры)\b.*$",
    re.IGNORECASE,
)

_SLUG_PROD_RE = re.compile(r"-(?:prod|feat|ft|official|slowed|reverb|uncensored)-.*$", re.IGNORECASE)
_SPACE_RE = re.compile(r"\s+")


def _slug_to_title(s: str) -> str:
    if not s or " " in s or "-" not in s:
        return s
    cleaned = re.sub(r"-\d+$", "", s.strip())
    cleaned = _SLUG_PROD_RE.sub("", cleaned)
    if "-" in cleaned:
        cleaned = cleaned.replace("-", " ").replace("_", " ")
    return _SPACE_RE.sub(" ", cleaned).strip()


def _strip_trailing_parens(s: str) -> str:
    stripped = _TRAILING_PAREN_RE.sub("", (s or "").strip()).strip(" -|/")
    return _SPACE_RE.sub(" ", stripped)


def _split_artist_aliases(artist: str) -> list[str]:
    raw = _clean_artist(artist)
    if not raw:
        return []
    aliases = [raw]
    for part in re.split(r"\s*(?:/|,|\||&|\bx\b)\s*", raw, flags=re.IGNORECASE):
        p = _clean_artist(part)
        if p and p not in aliases:
            aliases.append(p)
    return aliases


def _clean_artist(artist: str) -> str:
    s = (artist or "").strip()
    s = _TOPIC_RE.sub("", s)
    s = _VEVO_RE.sub("", s)
    s = _BRACKET_NOISE_RE.sub("", s)
    s = _TRAILING_FEAT_RE.sub("", s)
    s = _SPACE_RE.sub(" ", s).strip(" -|/")
    return s


def _clean_title(title: str) -> str:
    s = _slug_to_title((title or "").strip())
    # Apply bracket stripping repeatedly in case of nested/adjacent tags
    for _ in range(3):
        nxt = _BRACKET_NOISE_RE.sub("", s)
        if nxt == s:
            break
        s = nxt
    s = _SPEED_MOD_RE.sub("", s)
    s = _TRAILING_FEAT_RE.sub("", s)
    s = _SPACE_RE.sub(" ", s).strip(" -|/")
    return s


def normalize_query(title: str, artist: str) -> tuple[str, str]:
    """Clean YouTube/SoundCloud noise from ``(title, artist)`` for LRCLIB lookup."""
    clean_art = _clean_artist(artist)
    clean_tit = _clean_title(title)

    for sep in (" — ", " – ", " - "):
        if sep in clean_tit:
            left, right = clean_tit.split(sep, 1)
            left_clean = _clean_artist(left)
            right_clean = right.strip()
            if not clean_art and left_clean and right_clean:
                clean_art = left_clean
                clean_tit = right_clean
                break
            if clean_art and left_clean and right_clean:
                la = left_clean.casefold()
                ca = clean_art.casefold()
                if la == ca or la in ca or ca in la:
                    clean_tit = right_clean
                    if len(left_clean) < len(clean_art):
                        clean_art = left_clean
                    break

    clean_tit = _clean_title(clean_tit)
    return clean_tit, clean_art


# -- LRC / json3 / VTT parsers -------------------------------------------------

_LRC_TAG_RE = re.compile(r"\[(\d{1,3}):(\d{2})(?:[.:](\d{1,3}))?\]")
_LRC_OFFSET_RE = re.compile(r"^\[offset:\s*([+-]?\d+)\s*\]$", re.IGNORECASE)


def parse_lrc(raw: str) -> list[LyricLine]:
    """Parse LRC text into sorted ``(seconds, text)`` cues."""
    if not raw:
        return []

    offset_ms = 0
    lines_out: list[LyricLine] = []

    for raw_line in raw.splitlines():
        stripped = raw_line.strip()
        if not stripped:
            continue

        off_match = _LRC_OFFSET_RE.match(stripped)
        if off_match:
            try:
                offset_ms = int(off_match.group(1))
            except ValueError:
                pass
            continue

        tags = list(_LRC_TAG_RE.finditer(stripped))
        if not tags:
            continue

        text = _LRC_TAG_RE.sub("", stripped).strip()
        if not text:
            continue

        for m in tags:
            minutes = int(m.group(1))
            seconds = int(m.group(2))
            frac_str = m.group(3)
            frac = int(frac_str) / (10 ** len(frac_str)) if frac_str else 0.0
            ts = minutes * 60.0 + seconds + frac
            lines_out.append((ts, text))

    if offset_ms:
        delta = offset_ms / 1000.0
        lines_out = [(max(0.0, ts + delta), text) for ts, text in lines_out]

    lines_out.sort(key=lambda item: item[0])
    return lines_out


_NOISE_LINE_RE = re.compile(
    r"^(?:[\[\(]\s*(?:music|applause|laughter|cheering|singing|instrumental|sound|audio|inaudible|♪+)\s*[\]\)]|♪+)$",
    re.IGNORECASE,
)
_INLINE_NOISE_RE = re.compile(
    r"[\[\(]\s*(?:music|applause|laughter|cheering|instrumental)\s*[\]\)]",
    re.IGNORECASE,
)


def _clean_caption_text(text: str) -> str:
    s = html.unescape(text or "")
    s = _INLINE_NOISE_RE.sub("", s)
    s = _SPACE_RE.sub(" ", s).strip()
    if not s or _NOISE_LINE_RE.match(s):
        return ""
    return s


def _dedup_rolling_cues(raw_cues: list[LyricLine]) -> list[LyricLine]:
    """Deduplicate rolling YouTube caption cues while preserving timestamps."""
    out: list[LyricLine] = []
    for ts, raw_text in sorted(raw_cues, key=lambda item: item[0]):
        # Split multi-line rolling windows (e.g. "line A\nline B" -> "line B\nline C")
        sublines = [_clean_caption_text(part) for part in raw_text.splitlines()]
        sublines = [part for part in sublines if part]
        if not sublines:
            continue

        if out:
            prev_ts, prev_text = out[-1]
            # Drop leading sublines that repeat the tail of the previous cue
            if len(sublines) > 1 and prev_text.endswith(sublines[0]):
                sublines = sublines[1:]
            merged = " ".join(sublines)
            merged = _SPACE_RE.sub(" ", merged).strip()
            if not merged:
                continue
            if merged == prev_text:
                continue
            # Rolling prefix build-up within 2.5s
            if (ts - prev_ts) <= 2.5 and merged.startswith(prev_text):
                out[-1] = (prev_ts, merged)
                continue
            # Reverse: shorter substring emitted right after full line
            if (ts - prev_ts) <= 2.5 and prev_text.startswith(merged):
                continue
            out.append((ts, merged))
        else:
            merged = _SPACE_RE.sub(" ", " ".join(sublines)).strip()
            if merged:
                out.append((ts, merged))
    return out


def parse_json3(data: dict[str, Any]) -> list[LyricLine]:
    """Parse YouTube ``json3`` timed caption payload into deduplicated cues."""
    if not isinstance(data, dict):
        return []
    events = data.get("events")
    if not isinstance(events, list):
        return []

    raw_cues: list[LyricLine] = []
    for ev in events:
        if not isinstance(ev, dict):
            continue
        t_ms = ev.get("tStartMs")
        segs = ev.get("segs")
        if t_ms is None or not isinstance(segs, list):
            continue
        text = "".join(str(seg.get("utf8", "")) for seg in segs if isinstance(seg, dict))
        if not text.strip():
            continue
        raw_cues.append((max(0.0, float(t_ms) / 1000.0), text))
    return _dedup_rolling_cues(raw_cues)


_VTT_TIME_RE = re.compile(
    r"(?:(\d{1,2}):)?(\d{2}):(\d{2})[.,](\d{3})\s*-->\s*(?:(\d{1,2}):)?(\d{2}):(\d{2})[.,](\d{3})"
)
_VTT_TAG_RE = re.compile(r"<[^>]+>")


def _vtt_ts(h: str | None, m: str, s: str, ms: str) -> float:
    hours = int(h) if h else 0
    return hours * 3600.0 + int(m) * 60.0 + int(s) + int(ms) / 1000.0


def parse_vtt(raw: str) -> list[LyricLine]:
    """Parse WebVTT captions into deduplicated ``(seconds, text)`` cues."""
    if not raw:
        return []

    raw_cues: list[LyricLine] = []
    lines = raw.splitlines()
    i = 0
    n = len(lines)
    while i < n:
        m = _VTT_TIME_RE.search(lines[i])
        if not m:
            i += 1
            continue
        start_s = _vtt_ts(m.group(1), m.group(2), m.group(3), m.group(4))
        i += 1
        cue_lines: list[str] = []
        while i < n and lines[i].strip():
            cleaned = _VTT_TAG_RE.sub("", lines[i])
            if cleaned.strip():
                cue_lines.append(cleaned)
            i += 1
        if cue_lines:
            raw_cues.append((start_s, "\n".join(cue_lines)))
    return _dedup_rolling_cues(raw_cues)


# -- disk cache & offset persistence -------------------------------------------


def _cache_path_for(url: str) -> str:
    digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:16]
    return os.path.join(lyrics_cache_dir(), f"{digest}.json")


def _atomic_write_json(path: str, payload: Any) -> None:
    parent = os.path.dirname(path)
    os.makedirs(parent, exist_ok=True)
    tmp = f"{path}.tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def _load_cached_result(url: str) -> LyricsResult | None:
    path = _cache_path_for(url)
    if not os.path.isfile(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        source = str(data.get("source", "none"))
        if source == "error":
            return None
        fetched_at = float(data.get("fetched_at", 0.0))
        if source in _NEGATIVE_SOURCES and (time.time() - fetched_at) >= NEGATIVE_CACHE_TTL_S:
            return None
        raw_lines = data.get("lines", [])
        lines: list[LyricLine] = [(float(ts), str(txt)) for ts, txt in raw_lines]
        return LyricsResult(
            lines=lines,
            source=source,
            status_detail=str(data.get("status_detail", "")),
            url=str(data.get("url", url)),
            fetched_at=fetched_at,
        )
    except Exception:  # noqa: BLE001
        return None


def _save_cached_result(result: LyricsResult) -> None:
    if not result.url or result.source == "error":
        return
    payload = {
        "url": result.url,
        "source": result.source,
        "status_detail": result.status_detail,
        "fetched_at": result.fetched_at,
        "lines": [[ts, txt] for ts, txt in result.lines],
    }
    try:
        _atomic_write_json(_cache_path_for(result.url), payload)
    except OSError:
        pass


def load_offset_ms(url: str) -> int:
    """Load saved manual lyric offset in milliseconds for ``url``."""
    if not url:
        return 0
    path = lyrics_offsets_path()
    if not os.path.isfile(path):
        return 0
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict) and url in data:
            return int(data[url])
    except Exception:  # noqa: BLE001
        return 0
    return 0


def save_offset_ms(url: str, offset_ms: int) -> None:
    """Persist manual lyric offset in milliseconds for ``url`` atomically."""
    if not url:
        return
    path = lyrics_offsets_path()
    data: dict[str, int] = {}
    if os.path.isfile(path):
        try:
            with open(path, "r", encoding="utf-8") as fh:
                loaded = json.load(fh)
            if isinstance(loaded, dict):
                data = {str(k): int(v) for k, v in loaded.items()}
        except Exception:  # noqa: BLE001
            data = {}
    if offset_ms == 0:
        data.pop(url, None)
    else:
        data[url] = int(offset_ms)
    _atomic_write_json(path, data)


# -- HTTP & yt-dlp lookup ------------------------------------------------------


def _extract_partial_json_array(text: str) -> list[dict[str, Any]]:
    """Recover complete JSON objects from a truncated JSON array stream."""
    dec = json.JSONDecoder()
    items: list[dict[str, Any]] = []
    i = text.find("[")
    if i < 0:
        return items
    i += 1
    n = len(text)
    while i < n:
        while i < n and text[i] in " \t\r\n,":
            i += 1
        if i >= n or text[i] == "]":
            break
        try:
            obj, end = dec.raw_decode(text, i)
            if isinstance(obj, dict):
                items.append(obj)
            i = end
        except json.JSONDecodeError:
            break
    return items


def _http_get_bytes(url: str, accept: str | None = None, timeout: float = HTTP_TIMEOUT_S) -> bytes:
    headers = {"User-Agent": USER_AGENT, "Accept-Encoding": "gzip"}
    if accept:
        headers["Accept"] = accept
    req = Request(url, headers=headers)
    with urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
        encoding = (resp.headers.get("Content-Encoding") or "").lower()
        if "gzip" in encoding or raw[:2] == b"\x1f\x8b":
            raw = gzip.decompress(raw)
        return raw


def _http_get_json(url: str, timeout: float = HTTP_TIMEOUT_S) -> Any:
    headers = {"User-Agent": USER_AGENT, "Accept-Encoding": "gzip", "Accept": "application/json"}
    req = Request(url, headers=headers)
    chunks_text: list[str] = []
    decomp = zlib.decompressobj(16 + zlib.MAX_WBITS)
    is_gz: bool | None = None
    is_search = "/api/search" in url
    first_chunk_checked = False

    with urlopen(req, timeout=timeout) as resp:
        hdr_gz = "gzip" in (resp.headers.get("Content-Encoding") or "").lower()
        try:
            while True:
                chunk = resp.read(4096)
                if not chunk:
                    break
                if not first_chunk_checked:
                    first_chunk_checked = True
                    is_gz = hdr_gz or chunk[:2] == b"\x1f\x8b"
                if is_gz:
                    data = decomp.decompress(chunk)
                else:
                    data = chunk
                if data:
                    chunks_text.append(data.decode("utf-8", errors="replace"))
                    if is_search and sum(len(s) for s in chunks_text) >= 16384:
                        partial = _extract_partial_json_array("".join(chunks_text))
                        if len(partial) >= 6 and any(item.get("syncedLyrics") for item in partial):
                            return partial
            if is_gz:
                tail = decomp.flush()
                if tail:
                    chunks_text.append(tail.decode("utf-8", errors="replace"))
        except (TimeoutError, IncompleteRead, OSError, zlib.error):
            if chunks_text:
                partial = _extract_partial_json_array("".join(chunks_text))
                if partial:
                    return partial
            raise

    full_text = "".join(chunks_text)
    try:
        return json.loads(full_text)
    except json.JSONDecodeError:
        partial = _extract_partial_json_array(full_text)
        if partial:
            return partial
        raise


def _http_get_text(url: str, timeout: float = HTTP_TIMEOUT_S) -> str:
    return _http_get_bytes(url, timeout=timeout).decode("utf-8", errors="replace")


def _similarity(a: str, b: str) -> float:
    return SequenceMatcher(None, a.casefold(), b.casefold()).ratio()


def _score_candidate(
    cand: dict[str, Any],
    q_title: str,
    q_artist: str,
    duration: float,
) -> float:
    c_title = str(cand.get("trackName") or cand.get("name") or "")
    c_artist = str(cand.get("artistName") or "")
    score = _similarity(q_title, c_title) * 2.0
    if q_artist and c_artist:
        score += _similarity(q_artist, c_artist)
    c_dur = cand.get("duration")
    if duration > 0 and isinstance(c_dur, (int, float)):
        delta = abs(float(c_dur) - duration)
        if delta <= 5.0:
            score += 1.0 - (delta / 10.0)
        else:
            score -= min(2.0, delta / 30.0)
    return score


def _pick_synced_from_results(
    results: Any,
    q_title: str,
    q_artist: str,
    duration: float,
    *,
    min_title_sim: float = 0.0,
) -> tuple[list[LyricLine] | None, bool]:
    if not isinstance(results, list):
        return None, False

    saw_unsynced = False
    synced_candidates: list[tuple[float, dict[str, Any], list[LyricLine]]] = []
    for cand in results:
        if not isinstance(cand, dict):
            continue
        c_title = str(cand.get("trackName") or cand.get("name") or "")
        if min_title_sim > 0.0 and _similarity(q_title, _clean_title(c_title) or c_title) < min_title_sim:
            continue
        synced = cand.get("syncedLyrics") or ""
        if synced:
            parsed = parse_lrc(synced)
            if parsed:
                synced_candidates.append((_score_candidate(cand, q_title, q_artist, duration), cand, parsed))
                continue
        if cand.get("plainLyrics"):
            saw_unsynced = True

    if synced_candidates:
        synced_candidates.sort(key=lambda item: item[0], reverse=True)
        return synced_candidates[0][2], False
    return None, saw_unsynced


def _query_lrclib(
    url: str,
    q_title: str,
    q_artist: str,
    duration: float,
) -> tuple[LyricsResult | None, bool]:
    """Query LRCLIB ``/api/get`` then ``/api/search`` (with title-only fallback for SoundCloud reuploads).

    Returns ``(result_if_resolved, saw_unsynced_only)``.
    """
    saw_unsynced = False
    now = time.time()

    title_variants = [t for t in (q_title, _strip_trailing_parens(q_title)) if t]
    dedup_titles: list[str] = []
    for t in title_variants:
        if t not in dedup_titles:
            dedup_titles.append(t)

    artist_variants = _split_artist_aliases(q_artist)

    for tit in dedup_titles:
        for art in artist_variants:
            params: dict[str, Any] = {"track_name": tit, "artist_name": art}
            if duration > 0:
                params["duration"] = int(round(duration))
            get_url = f"https://lrclib.net/api/get?{urlencode(params)}"
            try:
                data = _http_get_json(get_url)
                if isinstance(data, dict):
                    if data.get("instrumental"):
                        return (
                            LyricsResult(
                                lines=[],
                                source="instrumental",
                                status_detail="instrumental",
                                url=url,
                                fetched_at=now,
                            ),
                            False,
                        )
                    synced = data.get("syncedLyrics") or ""
                    if synced:
                        lines = parse_lrc(synced)
                        if lines:
                            return (
                                LyricsResult(
                                    lines=lines,
                                    source="lrclib",
                                    status_detail="synced: lrclib",
                                    url=url,
                                    fetched_at=now,
                                ),
                                False,
                            )
                    if data.get("plainLyrics"):
                        saw_unsynced = True
            except HTTPError as exc:
                if exc.code != 404:
                    raise
            except URLError:
                raise

    if not dedup_titles and not artist_variants:
        return None, saw_unsynced

    # Search with artist + track variants first
    for tit in dedup_titles:
        if artist_variants:
            for art in artist_variants:
                search_url = f"https://lrclib.net/api/search?{urlencode({'track_name': tit, 'artist_name': art})}"
                best_lines, saw = _pick_synced_from_results(_http_get_json(search_url), tit, art, duration)
                saw_unsynced = saw_unsynced or saw
                if best_lines:
                    return (
                        LyricsResult(
                            lines=best_lines,
                            source="lrclib",
                            status_detail="synced: lrclib",
                            url=url,
                            fetched_at=now,
                        ),
                        False,
                    )

    # Title-only fallback: crucial when SoundCloud uploader != real artist (reuploads / uncensored)
    for tit in dedup_titles:
        search_url = f"https://lrclib.net/api/search?{urlencode({'track_name': tit})}"
        best_lines, saw = _pick_synced_from_results(
            _http_get_json(search_url),
            tit,
            "",
            duration,
            min_title_sim=0.78,
        )
        saw_unsynced = saw_unsynced or saw
        if best_lines:
            return (
                LyricsResult(
                    lines=best_lines,
                    source="lrclib",
                    status_detail="synced: lrclib",
                    url=url,
                    fetched_at=now,
                ),
                False,
            )

    if not dedup_titles and artist_variants:
        search_url = f"https://lrclib.net/api/search?{urlencode({'q': artist_variants[0]})}"
        best_lines, saw = _pick_synced_from_results(_http_get_json(search_url), "", artist_variants[0], duration)
        saw_unsynced = saw_unsynced or saw
        if best_lines:
            return (
                LyricsResult(
                    lines=best_lines,
                    source="lrclib",
                    status_detail="synced: lrclib",
                    url=url,
                    fetched_at=now,
                ),
                False,
            )

    return None, saw_unsynced


def _pick_caption_track(tracks_by_lang: dict[str, Any]) -> tuple[str, str] | None:
    """Pick ``(ext, url)`` preferring original-audio captions, then ru/en and ``json3`` over ``vtt``."""
    if not isinstance(tracks_by_lang, dict) or not tracks_by_lang:
        return None

    lang_order: list[str] = []
    for key in tracks_by_lang:
        if key.lower().endswith("-orig") and key not in lang_order:
            lang_order.append(key)
    for pref in ("ru", "en", "en-US", "en-GB"):
        if pref in tracks_by_lang and pref not in lang_order:
            lang_order.append(pref)
    for key in tracks_by_lang:
        if key.lower().startswith(("ru", "en")) and key not in lang_order:
            lang_order.append(key)
    for key in tracks_by_lang:
        if key not in lang_order:
            lang_order.append(key)

    for lang in lang_order:
        entries = tracks_by_lang.get(lang)
        if not isinstance(entries, list):
            continue
        for ext in ("json3", "vtt"):
            for entry in entries:
                if isinstance(entry, dict) and entry.get("ext") == ext and entry.get("url"):
                    return ext, str(entry["url"])
    return None


def _query_youtube_captions(url: str, allow_yt_auto: bool) -> LyricsResult | None:
    try:
        import yt_dlp  # noqa: PLC0415
    except ImportError:
        return None

    ydl_opts = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "extract_flat": False,
    }
    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=False)
    except Exception:  # noqa: BLE001
        return None

    if not isinstance(info, dict):
        return None

    candidates: list[tuple[str, str, dict[str, Any]]] = [
        ("yt_sub", "synced: yt-cc", info.get("subtitles") or {}),
    ]
    if allow_yt_auto:
        candidates.append(("yt_auto", "synced: yt-auto", info.get("automatic_captions") or {}))

    now = time.time()
    for src_tag, detail, lang_map in candidates:
        picked = _pick_caption_track(lang_map)
        if not picked:
            continue
        ext, cap_url = picked
        try:
            if ext == "json3":
                payload = _http_get_json(cap_url)
                lines = parse_json3(payload)
            else:
                raw_vtt = _http_get_text(cap_url)
                lines = parse_vtt(raw_vtt)
        except Exception:  # noqa: BLE001
            continue
        if lines:
            return LyricsResult(
                lines=lines,
                source=src_tag,
                status_detail=detail,
                url=url,
                fetched_at=now,
            )
    return None


def fetch_synced_lyrics(
    url: str,
    title: str,
    artist: str,
    duration: float,
    source_platform: str,
    allow_yt_auto: bool = True,
) -> LyricsResult:
    """Fetch time-synced lyrics with disk cache, LRCLIB primary, and YT caption fallback."""
    cached = _load_cached_result(url)
    if cached is not None:
        if cached.source == "yt_auto" and not allow_yt_auto:
            pass
        else:
            return cached

    q_title, q_artist = normalize_query(title, artist)
    saw_unsynced = False
    had_network_error = False
    error_detail = ""

    try:
        lrc_res, saw_unsynced = _query_lrclib(url, q_title, q_artist, duration)
        if lrc_res is not None:
            _save_cached_result(lrc_res)
            return lrc_res
    except (HTTPError, URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
        had_network_error = True
        error_detail = f"error: {exc}"

    url_cf = (url or "").casefold()
    is_youtube = (source_platform or "").strip().casefold() == "youtube" or (
        not (source_platform or "").strip() and ("youtube.com" in url_cf or "youtu.be" in url_cf)
    )
    if is_youtube:
        yt_res = _query_youtube_captions(url, allow_yt_auto=allow_yt_auto)
        if yt_res is not None:
            _save_cached_result(yt_res)
            return yt_res

    now = time.time()
    if saw_unsynced:
        res = LyricsResult(
            lines=[],
            source="rejected_unsynced",
            status_detail="rejected: unsynced only",
            url=url,
            fetched_at=now,
        )
    elif had_network_error:
        res = LyricsResult(
            lines=[],
            source="error",
            status_detail=error_detail or "error: lookup failed",
            url=url,
            fetched_at=now,
        )
    else:
        res = LyricsResult(
            lines=[],
            source="none",
            status_detail="none found",
            url=url,
            fetched_at=now,
        )
    _save_cached_result(res)
    return res
