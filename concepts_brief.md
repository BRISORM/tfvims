# TFVIMS Player — Concepts Brief (`music-player` -> `tfvims`)

* **Author:** `brisorm`
* **Project Root:** `/home/brisorm/music-player`
* **Mode:** Multi-Lens Brainstorm Synthesis (7/7 Goldfish Reviews Complete)

| Reviewer | Status | Key Contribution |
| --- | --- | --- |
| `egm-codebase-details` | completed | Line-level rebrand audit, `~/.local/bin/tfvims`, cache versioning, DSP/lyric observability |
| `egm-structural` | completed | Clean domain/UI module boundaries (`paths`, `visuals`, `lyrics`, `dsp`), `ContentSwitcher` layout |
| `egm-zoom-out` | completed | YAGNI guardrails: normalize RGB frames on disk (not Rich `Strip`s), tab-based integration |
| `egm-comprehension` | completed | Unambiguous UX for Karaoke + DSP tabs, keybind scoping, Hyprland/MPRIS cutover clarity |
| `egm-inventive-catalyst` | completed | TRIZ resolutions: labeled `mpv` `af-command` updates, `dt`-normalized 24/60 FPS, lazy caption fetch |
| `egm-design` | completed | Clipping/limiter safety, bounded GIF RAM/CPU, `Rate`-scaled RPC/MPRIS/Karaoke clock sync |
| `egm-implementation-readiness` | completed | Exact `lavfi` syntax, `lrclib.net` + `yt-dlp` contracts, idempotent `.migrated` copy, `pytest` plan |

---

## 1. Product Identity, Rebrand & XDG Storage Migration

* **Canonical Identifiers** (centralized in a single new `src/paths.py`):
  * Display name: `TFVIMS player` (`App.TITLE`), idle ASCII banner: `"TFVIMS"`.
  * Package & CLI entrypoint: `name = "tfvims"`, `authors = [{ name = "brisorm" }]`, primary script `tfvims = "src.__main__:main"` (plus optional legacy alias `music-player = "src.__main__:main"` in `pyproject.toml`, with `~/.local/bin/tfvims` symlinked to `.venv/bin/tfvims`).
  * Environment variables: `TFVIMS_FONT_SIZE` and `TFVIMS_HD_WIN` (reading legacy `MUSIC_PLAYER_FONT_SIZE` / `MUSIC_PLAYER_HD_WIN` as fallbacks).
  * Runtime / IPC identifiers:
    * `mpv` socket: `$XDG_RUNTIME_DIR/tfvims-mpv-{pid}.sock`
    * `cava` temp config: `tfvims-cava-*.conf`
    * MPRIS2 bus: `org.mpris.MediaPlayer2.tfvims` (`Identity = "TFVIMS player"`, `DesktopEntry = "tfvims"`, track paths `/org/tfvims/track/...`)
    * Discord RPC: `large_text = "{source} :: TFVIMS player"` (note: Discord activity header still reflects the Discord Developer Portal app name for `client_id`)
    * Kitty / Alacritty window class: `--class tfvims` (`--title "TFVIMS player"`).
* **XDG Directory Separation**:
  * Config (`CONFIG_DIR`): `$XDG_CONFIG_HOME/tfvims` — `config.toml`, `favorites.json`, `playlists.json`, `state.json` (`"schema_version": 2`), `lyrics_offsets.json`, and user-imported `custom_cover.<ext>`.
  * Cache (`CACHE_DIR`): `$XDG_CACHE_HOME/tfvims` — `visuals/` (normalized GIF frames) and `lyrics/` (cached synced `.lrc` / caption payloads).
* **Non-Destructive Idempotent Migration**:
  * On startup before loading config or library: if `$XDG_CONFIG_HOME/music-player` exists and `CONFIG_DIR/.migrated` does **not** exist, copy each missing file (`config.toml`, `favorites.json`, `playlists.json`, `state.json`) via atomic `.tmp` + `os.replace`, then write `CONFIG_DIR/.migrated`. Never delete `~/.config/music-player`, ensuring safe rollback and zero resurrection of deleted files.

---

## 2. Module Architecture & State Boundaries

To avoid turning `src/app.py` and `src/widgets.py` into unmaintainable monoliths, new subsystems live in pure-Python domain modules with **zero Textual imports**:

* `src/paths.py` — canonical app identity constants, XDG config/cache paths, and one-shot idempotent migration.
* `src/visuals.py` — local image / animated `.gif` & `.webp` importer (RGBA disposal compositing, `<=256×256` square crop, `<=180` frame cap, `<=25 MB` guard), normalized disk cache (`CACHE_SCHEMA_VERSION` + `(mtime_ns, size)` key, atomic `.tmp` writes, LRU eviction), and async generation-guarded rasterization.
* `src/lyrics.py` — cleaned query normalizer (strips YouTube ` - Topic`, `VEVO`, `(Official ...)`, `slowed`/`nightcore`/`reverb`), `lrclib.net` HTTP client, lazy `yt-dlp` timed subtitle fallback (`json3`/`vtt` parser + rolling-line deduplicator), strict unsynced plain-text rejection, and disk cache.
* `src/dsp.py` — `DSPState` dataclass (5-band EQ, bass boost, distortion/drive, reverb/echo, speed, `pitch_lock`, bypass, presets), labeled `mpv` `lavfi` filter graph builder with mandatory trailing soft limiter, and debounced IPC dispatcher.
* `src/clock.py` (or lightweight `PlaybackClock` helper) — records `(anchor_pos, anchor_mono, speed, paused, buffering)` so 24/60 Hz Karaoke rendering computes smooth rate-aware `media_pos` without waiting for `mpv`'s coarse `time-pos` ticks.
* **UI Panels**: `src/lyrics_view.py` (`LyricsView` + compact deck ticker) and `src/dsp_panel.py` (`AudioFxPanel` with ASCII `ParamSlider` widgets + preset bar), communicating with `MusicApp` via Textual `Message`s rather than reaching into `self.app` internals.

---

## 3. Transparent ASCII TUI Layout & Responsive Breakpoints

* **Preserved Transparency Invariant**: `ansi_color=True`, `Screen { background: ansi_default; }`, `bgcolor=None` on all passive surfaces (no opaque background fill, no blocky `bgcolor` bloom tiles) so Kitty opacity and Hyprland blur remain untouched.
* **Tab-Multiplexed `#body` (`ContentSwitcher`)**:
  * Tabs `1`–`6`: `1:queue`, `2:search`, `3:favs`, `4:lists`, `5:lyrics`, `6:fx`.
  * `#colhead` + `TrackList` are shown for tabs `1`–`4`; `LyricsView` (`5:lyrics`) and `AudioFxPanel` (`6:fx`) swap cleanly into `#body` while keeping `#deck` (cover / custom GIF, scalable Cyrillic+Latin `TrackBanner`, seek, transport, volume) and bottom `Visualizer` visible simultaneously.
  * **Optional Live Lyric Ribbon**: 1-line synced lyric ticker on `#deck` (toggleable, visible when synced lyrics exist even while browsing `queue`/`search`).
  * **Ultra-wide `-micro` (`w >= 180, h >= 68`, 6pt font)**: optional side-by-side split inside `#right` (e.g., `queue` + live `lyrics`) without crowding standard tiles.
  * **Status Line Observability (`#status`)**: surfaces active DSP state (`dsp:slowed 0.85x` / `dsp:flat`), FPS cap (`60fps` / `24fps`), `mpris`, and `rpc`.
* **Keybind Scoping (Zero Collisions)**:
  * Global bindings (`space`, `n`/`p`, `left`/`right` seek, `+`/`-` volume, `1`–`6` tabs, `v` art mode, `m` viz mode, `z`/`Z` font zoom) remain intact.
  * Inside focused `AudioFxPanel`, `left`/`right`/`up`/`down` adjust the selected slider and call `event.stop()` so they never trigger global seek.
  * Dedicated non-conflicting shortcuts: `c` toggle custom/track cover, `g` import custom cover path, `F` toggle 24/60 FPS, `x` DSP bypass toggle, `[` / `]` (or `,` / `.` in Lyrics tab) nudge lyric offset `-100ms` / `+100ms`.

---

## 4. Subsystem 1 — Custom Disk-Cached ASCII Visuals & 24/60 FPS

* **Import & Persistence**:
  * User provides a local `.gif`, `.webp`, `.png`, or `.jpg` via `PromptScreen` (`~` expansion, `<= 25 MB` check) or `--custom-cover <path>`.
  * Source file is copied atomically to `CONFIG_DIR/custom_cover.<ext>` (removing prior `custom_cover.*`) so deleting/moving the original file never breaks the player; `custom_cover_enabled: bool` persists in `state.json`.
* **Two-Tier Caching (No Fragile `Strip` Disk Serialization)**:
  * **Disk cache (`CACHE_DIR/visuals/<hash>.npz`)**: stores normalized square-cropped RGB frames (`<=256×256`, `<=180` frames via uniform subsampling, proper Pillow `ImageSequence` RGBA canvas compositing for GIF disposal methods) + `durations_ms` array + `CACHE_SCHEMA_VERSION`. Self-heals on corrupt files and enforces an LRU size cap.
  * **In-memory `Strip` cache**: rasterizes frames for the active `(w, h, art_mode)` in a background `@work(thread=True, exclusive=True, group="cover-raster")` worker with a generation token (immediately aborting stale work on terminal resize or `art_mode` switch).
* **Decoupled Track Thumbnails**:
  * Custom cover overrides **only** the TUI `Cover` widget. Background `thumbnail_for()` resolution runs independently so MPRIS2 (`mpris:artUrl`) and Discord RPC (`large_image`) always display the real track artwork.
* **Delta-Time (`dt`) Normalized 24 / 60 FPS Toggle**:
  * User-selectable `fps: Literal[24, 60]` (persisted in `state.json`, CLI `--fps 24|60`, hotkey `F`).
  * `TrackBanner`, `Visualizer`, and `Cover` step using monotonic `dt` (clamped `[0.005, 0.1]`) so marquee speed, spectrum decay, and GIF frame durations stay identical at both 24 and 60 FPS.
  * Toggling FPS dynamically recreates the Textual frame interval (`1 / fps`) and restarts `Cava(bars=128, framerate=fps)`.

---

## 5. Subsystem 2 — Time-Synced Karaoke Lyrics

* **Strict Time-Synced Policy**:
  * Unsynced plain-text walls are **rejected** (never shown as static blocks). The `5:lyrics` header explicitly shows provenance/status (`synced: lrclib`, `synced: yt-cc`, `rejected: unsynced only`, `none found`, `loading...`).
* **Lookup Pipeline (300ms Track-Change Debounce + Track-ID Generation Guard)**:
  1. **Disk Cache (`CACHE_DIR/lyrics/<sha256(url)[:16]>.json`)**: instant hit; negative `"none"` entries expire after 24h.
  2. **Primary — `lrclib.net`** (no auth):
     * `GET /api/get?track_name=...&artist_name=...&duration=<int>` (6s timeout, custom `User-Agent: TFVIMS-player/0.2`).
     * Fallback `GET /api/search?q=<artist track>`: score candidates by cleaned title/artist similarity + duration delta (`<=5s` preferred) and require non-empty `syncedLyrics`.
  3. **Secondary — YouTube Timed Captions (`yt-dlp`)**:
     * Triggered lazily **only** on `lrclib.net` miss for YouTube tracks (non-flat `extract_info(download=False)` in a worker thread).
     * Prefers manual `subtitles` over `automatic_captions`, parses `json3` (fallback `vtt`), deduplicates rolling caption windows, and strips instrumental noise tags (`[Music]`).
* **LRC Parser & Sync Math**:
  * Parses `[mm:ss.xx]` / `[mm:ss.xxx]`, expands multi-timestamp lines (`[00:12.00][01:05.00]`), honors `[offset:]` headers, and sorts cues.
  * Active line lookup via `bisect_right` against:
    `effective_pos = anchor_pos + (0.0 if paused or buffering else (monotonic() - anchor_mono) * speed) + (offset_ms / 1000.0)`.
  * Manual per-track `offset_ms` nudges persist in `CONFIG_DIR/lyrics_offsets.json` (surviving cache clears). Clicking any lyric line seeks `mpv` directly to that timestamp.

---

## 6. Subsystem 3 — Real-Time `mpv` Audio DSP & Rate Synchronization

* **DSP Controls (`src/dsp.py`)**:
  * **5-Band Graphic EQ**: `60 Hz`, `230 Hz`, `910 Hz`, `3600 Hz`, `14000 Hz` (`-12..+12 dB`).
  * **Fun / Creative FX**: `Bass Boost` (`0..+15 dB`), `Distortion / Drive` (`0..100%`), `Reverb / Echo` (`0..100%`), `Speed` (`0.50x..2.00x`), `Pitch Lock` (`audio-pitch-correction=yes|no`), and instant global `Bypass`.
  * **Built-in Presets**: `flat`, `bass boost`, `phonk / distortion`, `slowed + reverb` (`0.84x`, `pitch_lock=False`, reverb `55%`), `nightcore / speed up` (`1.24x`, `pitch_lock=False`), `vocal`.
* **Dropout-Free `mpv` `lavfi` Filter Topology**:
  * Uses labeled filters (`@eq0..@eq4`, `@bass`, `@dist`, `@rev`, `@lim`) built strictly from built-in FFmpeg `lavfi` filters (`equalizer`, `bass`, `asoftclip=type=tanh` / `acrusher`, `aecho`, and mandatory trailing `alimiter=limit=0.95:attack=5:release=50` + headroom compensation whenever positive gain/drive is active).
  * Continuous EQ/gain slider drags send `af-command <label>` (zero graph rebuild); structural filter toggles (enabling/disabling reverb/distortion) are debounced by **150ms** and applied via `mpv.command(["set_property", "af", chain])` with error reporting to `#status`.
  * Observes `speed` and `audio-pitch-correction` in `MPVController._OBSERVED_PROPERTIES`.
* **Cross-Subsystem Rate Synchronization**:
  * **Karaoke**: interpolates media clock using live `speed`.
  * **MPRIS2 (`src/mpris.py`)**: exposes writable `Rate` (`0.5..2.0`), updates `MinimumRate = 0.5` / `MaximumRate = 2.0`, tracks `rate` in `MprisServer.sync()`, and emits `Seeked(Position)` on speed change.
  * **Discord RPC (`src/rpc.py`)**: scales progress timestamps by `1 / speed` (`start = int(now - pos / speed)`, `end = int(now + max(0, dur - pos) / speed)`) with >=1.5s debounce on speed changes.

---

## 7. Verification & Acceptance Criteria

1. **Automated Unit & Smoke Tests (`pytest` + `pytest-asyncio`)**:
   * **Migration**: fresh copy, idempotency via `.migrated`, partial target dir safety, legacy `state.json` upgrade.
   * **Lyrics**: LRC multi-timestamp + 2/3-digit ms + `[offset:]` parsing, `json3`/`vtt` deduplication, strict rejection of plain-text-only responses, speed+offset clock interpolation.
   * **DSP**: headless `mpv --no-video --ao=null --length=0.2 lavfi://sine=frequency=440` smoke test validating every preset filter graph against the installed `mpv`/FFmpeg build with zero errors.
   * **Visuals & RPC**: synthetic animated GIF RGBA disposal compositing + frame capping; Discord RPC timestamp scaling at `0.75x` and `1.25x`.
   * **TUI Pilot (`run_test()`)**: tab switching `1`–`6` (`queue`, `lyrics`, `fx`), focus-scoped FX slider keybinds (no seek collision), transparent `ESC[49m` check, and responsive `-narrow`/`-short`/`-micro` breakpoints.
2. **Live Integration Checks**:
   * `playerctl -p tfvims metadata` / `status` / `position` / `Rate` updates cleanly in Serpantinum Quickshell media widget.
   * Dragging EQ/speed sliders during live audio playback produces no audible dropouts or clipping.

---

### Recommended Implementation Staging
1. **Stage 1 — Rebrand & Migration**: `src/paths.py`, `tfvims` CLI + `~/.local/bin/tfvims`, idempotent `~/.config/music-player` -> `~/.config/tfvims` migration, MPRIS/RPC/Kitty branding.
2. **Stage 2 — Custom ASCII Visuals & 24/60 FPS**: `src/visuals.py`, `dt`-normalized `TrackBanner`/`Visualizer`/`Cover`, disk-cached GIF/image import, decoupled thumbnail fetcher.
3. **Stage 3 — Real-Time Audio DSP & Rate Sync**: `src/dsp.py`, `src/dsp_panel.py`, `6:fx` tab, labeled `mpv` filters + limiter, MPRIS `Rate` + RPC speed scaling.
4. **Stage 4 — Time-Synced Karaoke Lyrics**: `src/lyrics.py`, `src/lyrics_view.py`, `5:lyrics` tab + optional deck lyric ribbon, `lrclib.net` + lazy YouTube timed caption fallback, offset nudging.
