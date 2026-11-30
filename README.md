# TFVIMS player (`tfvims`)

Transparent **60-FPS 2-pane ASCII TUI** music player for **YouTube** & **SoundCloud**, built for Hyprland / Kitty glass blur + dynamic **Serpantinum** (`matugen`) wallpaper colors.

## One-Command Install (Arch / Ubuntu / Debian / Fedora)

```bash
curl -fsSL https://raw.githubusercontent.com/brisorm/tfvims/main/install.sh | bash
```

Launch:

```bash
tfvims --no-rpc              # run with Discord RPC disabled
tfvims                       # full experience (with Discord RPC if config.toml has client_id)
tfvims -w --no-rpc           # open in a dedicated 6.0pt window (--class tfvims)
tfvims --fps 24              # 24 FPS mode (toggle live with Shift+F)
```

Update anytime in one command:

```bash
tfvims --update
```

> Your config, favorites, playlists, session state, and lyric offsets are stored in `~/.config/tfvims/` (and cached covers/lyrics in `~/.cache/tfvims/`) — updates never touch your data. Existing `~/.config/music-player/` data is automatically migrated on first launch.

## Key Features

- **Native Terminal Transparency**: uses `ansi_default` (`ESC[49m`) everywhere so Kitty's opacity and Hyprland's background blur show cleanly through the entire interface — no opaque boxes or blocky cell backgrounds.
- **2-Pane Widescreen Deck** (collapses automatically on narrow tiles):
  - **Left Deck**: 1:1 aspect-locked cover art (`ascii` / `blocks` / `braille` / `hd`) + custom animated GIF/WebP cover (`g` to import, `c` to toggle), scalable **Cyrillic + Latin** big ASCII banner, live synced lyric ribbon, seek bar, transport controls, and volume.
  - **Right Browser**: search/URL bar, 6 tabs (`1:queue`, `2:search`, `3:favs`, `4:lists`, `5:lyrics`, `6:fx`), and a 24/60-FPS unbuffered `cava` ASCII spectrum.
- **Synced Karaoke Lyrics (`5:lyrics`)**: LRCLIB + YouTube timed subtitles with typewriter/karaoke sweep, click-to-seek, and per-track offset nudge (`,` / `.`).
- **Real-Time Audio DSP (`6:fx`)**: 5-band EQ, bass boost, saturation, reverb, speed (`0.5x–2.0x`), pitch lock / tape mode, presets (`phonk`, `slowed + reverb`, `nightcore`, `vocal`), and instant bypass (`x`).
- **Native D-Bus MPRIS2 (`org.mpris.MediaPlayer2.tfvims`)**: live metadata, artwork, seek, and writable `Rate` for Quickshell / `playerctl` / media keys.
- **Thread-Isolated Discord RPC**: runs in its own event loop thread (`--no-rpc` to disable).
