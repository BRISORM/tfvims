"""Persistent storage: favorites, named playlists and session state."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict
import fcntl
import json
import os
from typing import Any, Iterator

from .models import Track
from .paths import (
    STATE_SCHEMA_VERSION,
    config_dir,
    favorites_path,
    playlists_path,
    state_path,
)

_FIELDS = set(Track.__dataclass_fields__)


def _read(path: str, default: Any) -> Any:
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


def _write(path: str, data: Any) -> None:
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp = f"{path}.tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


@contextmanager
def _library_lock() -> Iterator[None]:
    os.makedirs(config_dir(), exist_ok=True)
    lock_file = os.path.join(config_dir(), ".library.lock")
    with open(lock_file, "a+", encoding="utf-8") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def tracks_from(data: Any) -> list[Track]:
    out: list[Track] = []
    for item in data if isinstance(data, list) else []:
        if isinstance(item, dict) and item.get("webpage_url"):
            try:
                out.append(Track(**{k: v for k, v in item.items() if k in _FIELDS}))
            except TypeError:
                continue
    return out


def tracks_to(tracks: list[Track]) -> list[dict]:
    return [asdict(t) for t in tracks]


class Library:
    def __init__(self) -> None:
        self.favorites: list[Track] = []
        self.playlists: dict[str, list[Track]] = {}
        self._fav_urls: set[str] = set()
        self.reload()

    def reload(self) -> None:
        self.favorites = tracks_from(_read(favorites_path(), []))
        raw = _read(playlists_path(), {})
        self.playlists = {
            str(k): tracks_from(v) for k, v in (raw.items() if isinstance(raw, dict) else [])
        }
        self._fav_urls = {t.webpage_url for t in self.favorites}

    # -- favorites ------------------------------------------------------------

    def is_fav(self, track: Track | None) -> bool:
        return track is not None and track.webpage_url in self._fav_urls

    def toggle_fav(self, track: Track) -> bool:
        """Toggle favorite state safely across concurrent instances. Returns the new state."""
        url = track.webpage_url
        with _library_lock():
            disk_favs = tracks_from(_read(favorites_path(), []))
            disk_urls = {t.webpage_url for t in disk_favs}
            if url in self._fav_urls or url in disk_urls:
                self.favorites = [t for t in disk_favs if t.webpage_url != url]
                self._fav_urls = {t.webpage_url for t in self.favorites}
                state = False
            else:
                self.favorites = [*disk_favs, track]
                self._fav_urls = {t.webpage_url for t in self.favorites}
                state = True
            _write(favorites_path(), tracks_to(self.favorites))
        return state

    # -- playlists ------------------------------------------------------------

    def _save_playlists_unlocked(self) -> None:
        _write(playlists_path(), {k: tracks_to(v) for k, v in self.playlists.items()})

    def _merge_playlists_from_disk_unlocked(self) -> None:
        raw = _read(playlists_path(), {})
        if isinstance(raw, dict):
            self.playlists = {str(k): tracks_from(v) for k, v in raw.items()}

    def unique_name(self, base: str) -> str:
        base = (base or "playlist").strip()[:60] or "playlist"
        name, n = base, 2
        while name in self.playlists:
            name = f"{base} ({n})"
            n += 1
        return name

    def create(self, name: str, tracks: list[Track] | None = None) -> str:
        with _library_lock():
            self._merge_playlists_from_disk_unlocked()
            real = self.unique_name(name)
            self.playlists[real] = list(tracks or [])
            self._save_playlists_unlocked()
        return real

    def delete(self, name: str) -> None:
        with _library_lock():
            self._merge_playlists_from_disk_unlocked()
            self.playlists.pop(name, None)
            self._save_playlists_unlocked()

    def rename(self, old: str, new: str) -> str:
        with _library_lock():
            self._merge_playlists_from_disk_unlocked()
            if old not in self.playlists or not new.strip() or new == old:
                return old
            real = self.unique_name(new)
            self.playlists = {(real if k == old else k): v for k, v in self.playlists.items()}
            self._save_playlists_unlocked()
            return real

    def add_to(self, name: str, tracks: list[Track]) -> int:
        with _library_lock():
            self._merge_playlists_from_disk_unlocked()
            pl = self.playlists.setdefault(name, [])
            have = {t.webpage_url for t in pl}
            added = [t for t in tracks if t.webpage_url not in have]
            pl.extend(added)
            self._save_playlists_unlocked()
        return len(added)

    def remove_from(self, name: str, index: int) -> None:
        with _library_lock():
            self._merge_playlists_from_disk_unlocked()
            pl = self.playlists.get(name)
            if pl is not None and 0 <= index < len(pl):
                pl.pop(index)
                self._save_playlists_unlocked()

    # -- session --------------------------------------------------------------

    @staticmethod
    def load_state() -> dict:
        data = _read(state_path(), {})
        return data if isinstance(data, dict) else {}

    @staticmethod
    def save_state(state: dict) -> None:
        payload = {**state, "schema_version": STATE_SCHEMA_VERSION}
        try:
            _write(state_path(), payload)
        except OSError:
            pass
