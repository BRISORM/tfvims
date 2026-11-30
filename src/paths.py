"""Centralized application identifiers, XDG paths, and legacy config migration."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
import shutil

APP_NAME = "TFVIMS player"
APP_ID = "tfvims"
AUTHOR = "brisorm"
MPRIS_BUS = "org.mpris.MediaPlayer2.tfvims"
MPRIS_TRACK_PREFIX = "/org/tfvims/track"
STATE_SCHEMA_VERSION = 2

LEGACY_APP_ID = "music-player"
MIGRATION_FILES = ("config.toml", "favorites.json", "playlists.json", "state.json")


def _xdg_config_home() -> str:
    return os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")


def _xdg_cache_home() -> str:
    return os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")


def config_dir() -> str:
    """Return the active TFVIMS config directory."""
    return os.path.join(_xdg_config_home(), APP_ID)


def cache_dir() -> str:
    """Return the active TFVIMS cache directory."""
    return os.path.join(_xdg_cache_home(), APP_ID)


def legacy_config_dir() -> str:
    """Return the legacy music-player config directory."""
    return os.path.join(_xdg_config_home(), LEGACY_APP_ID)


def config_toml_path() -> str:
    return os.path.join(config_dir(), "config.toml")


def favorites_path() -> str:
    return os.path.join(config_dir(), "favorites.json")


def playlists_path() -> str:
    return os.path.join(config_dir(), "playlists.json")


def state_path() -> str:
    return os.path.join(config_dir(), "state.json")


def lyrics_offsets_path() -> str:
    return os.path.join(config_dir(), "lyrics_offsets.json")


def visuals_cache_dir() -> str:
    return os.path.join(cache_dir(), "visuals")


def lyrics_cache_dir() -> str:
    return os.path.join(cache_dir(), "lyrics")


def migration_marker_path() -> str:
    return os.path.join(config_dir(), ".migrated")


def migrate_legacy_config() -> list[str]:
    """Copy legacy config files into the new config dir without modifying source files."""
    src_dir = legacy_config_dir()
    marker = migration_marker_path()
    if not os.path.isdir(src_dir) or os.path.exists(marker):
        return []

    dst_dir = config_dir()
    os.makedirs(dst_dir, exist_ok=True)

    copied: list[str] = []
    for filename in MIGRATION_FILES:
        src = os.path.join(src_dir, filename)
        dst = os.path.join(dst_dir, filename)
        if os.path.isfile(src) and not os.path.exists(dst):
            tmp = dst + ".tmp"
            shutil.copy2(src, tmp)
            os.replace(tmp, dst)
            copied.append(filename)

    marker_tmp = marker + ".tmp"
    metadata = {
        "migrated_at": datetime.now(timezone.utc).isoformat(),
        "source": src_dir,
        "copied": copied,
    }
    with open(marker_tmp, "w", encoding="utf-8") as fh:
        json.dump(metadata, fh, ensure_ascii=False, indent=2)
    os.replace(marker_tmp, marker)

    return copied
