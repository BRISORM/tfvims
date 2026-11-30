"""Unit tests for XDG paths, legacy migration, and Library state schema versioning."""

from __future__ import annotations

import json

from src.library import Library
from src.paths import (
    MIGRATION_FILES,
    STATE_SCHEMA_VERSION,
    config_dir,
    legacy_config_dir,
    migrate_legacy_config,
    migration_marker_path,
    state_path,
)


def test_fresh_migration_copies_non_destructively(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))

    legacy = tmp_path / "music-player"
    legacy.mkdir()
    sample_contents = {
        "config.toml": "[playback]\nvolume = 75\n",
        "favorites.json": '[{"webpage_url": "https://example.com/1"}]',
        "playlists.json": '{"chill": []}',
        "state.json": '{"volume": 75}',
    }
    for name, content in sample_contents.items():
        (legacy / name).write_text(content, encoding="utf-8")

    copied = migrate_legacy_config()

    assert copied == list(MIGRATION_FILES)
    target = tmp_path / "tfvims"
    assert config_dir() == str(target)
    assert legacy_config_dir() == str(legacy)
    assert (target / ".migrated").is_file()
    assert migration_marker_path() == str(target / ".migrated")

    for name, content in sample_contents.items():
        assert (target / name).read_text(encoding="utf-8") == content
        assert (legacy / name).read_text(encoding="utf-8") == content


def test_migration_idempotent_does_not_resurrect_deleted_file(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))

    legacy = tmp_path / "music-player"
    legacy.mkdir()
    (legacy / "favorites.json").write_text("[]", encoding="utf-8")
    (legacy / "state.json").write_text('{"volume": 50}', encoding="utf-8")

    first = migrate_legacy_config()
    assert first == ["favorites.json", "state.json"]

    migrated_favs = tmp_path / "tfvims" / "favorites.json"
    migrated_favs.unlink()

    second = migrate_legacy_config()
    assert second == []
    assert not migrated_favs.exists()
    assert (legacy / "favorites.json").is_file()


def test_partial_target_does_not_overwrite_existing(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))

    legacy = tmp_path / "music-player"
    legacy.mkdir()
    (legacy / "favorites.json").write_text('[{"webpage_url": "legacy"}]', encoding="utf-8")
    (legacy / "playlists.json").write_text('{"legacy_pl": []}', encoding="utf-8")

    target = tmp_path / "tfvims"
    target.mkdir()
    existing_favs = '[{"webpage_url": "existing"}]'
    (target / "favorites.json").write_text(existing_favs, encoding="utf-8")

    copied = migrate_legacy_config()

    assert copied == ["playlists.json"]
    assert (target / "favorites.json").read_text(encoding="utf-8") == existing_favs
    assert (target / "playlists.json").read_text(encoding="utf-8") == '{"legacy_pl": []}'
    assert (target / ".migrated").is_file()


def test_library_state_schema_version_and_legacy_load(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))

    target = tmp_path / "tfvims"
    target.mkdir()
    legacy_state = {"volume": 65, "shuffle": False}
    (target / "state.json").write_text(json.dumps(legacy_state), encoding="utf-8")

    loaded_legacy = Library.load_state()
    assert loaded_legacy == legacy_state

    new_state = {"volume": 80, "shuffle": True}
    Library.save_state(new_state)

    assert "schema_version" not in new_state
    saved = json.loads((target / "state.json").read_text(encoding="utf-8"))
    assert saved["schema_version"] == STATE_SCHEMA_VERSION
    assert saved["volume"] == 80
    assert saved["shuffle"] is True
    assert Library.load_state() == saved


def test_library_toggle_fav_merges_across_concurrent_instances(tmp_path, monkeypatch):
    from src.models import Track

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    lib_a = Library()
    lib_b = Library()

    t1 = Track("https://example.com/orion1", "Orion 1", "Orion", 200.0, "YouTube")
    t2 = Track("https://example.com/orion2", "Orion 2", "Orion", 210.0, "YouTube")

    assert lib_a.toggle_fav(t1) is True
    # Older instance lib_b adds t2 and must NOT overwrite t1 written by lib_a!
    assert lib_b.toggle_fav(t2) is True

    reloaded = Library()
    assert [t.webpage_url for t in reloaded.favorites] == [t1.webpage_url, t2.webpage_url]
