"""Entry point: ``python -m src`` / ``tfvims``."""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys

try:
    import tomllib
except ModuleNotFoundError:  # Python < 3.11
    tomllib = None  # type: ignore

from .paths import APP_ID, APP_NAME, config_toml_path, migrate_legacy_config
from .rpc import default_client_id


def _is_hd_win() -> bool:
    return (
        os.environ.get("TFVIMS_HD_WIN") == "1"
        or os.environ.get("MUSIC_PLAYER_HD_WIN") == "1"
    )


def _find_ytdlp() -> str | None:
    path = shutil.which("yt-dlp")
    if path:
        return path
    local = os.path.join(os.path.dirname(sys.executable), "yt-dlp")
    if os.path.exists(local):
        return local
    return None


def _load_config() -> dict:
    if tomllib is None:
        return {}
    try:
        with open(config_toml_path(), "rb") as fh:
            data = tomllib.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _resolve_client_id(arg_value: str | None) -> str | None:
    cfg = _load_config()
    rpc_cfg = cfg.get("rpc", cfg) if isinstance(cfg, dict) else {}
    for value in (
        arg_value,
        os.environ.get("DISCORD_CLIENT_ID"),
        rpc_cfg.get("client_id") if isinstance(rpc_cfg, dict) else None,
        cfg.get("client_id"),
    ):
        if value:
            return str(value).strip() or None
    return default_client_id()


def _resolve_default_font_size() -> float:
    cfg = _load_config()
    for candidate in (
        os.environ.get("TFVIMS_FONT_SIZE"),
        os.environ.get("MUSIC_PLAYER_FONT_SIZE"),
        cfg.get("font_size") if isinstance(cfg, dict) else None,
    ):
        if candidate is not None:
            try:
                return float(candidate)
            except (TypeError, ValueError):
                continue
    return 6.0


def _self_update() -> int:
    """Update TFVIMS player from its git origin and refresh packages in this venv."""
    repo_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if not os.path.isdir(os.path.join(repo_dir, ".git")):
        print(f"Error: {repo_dir} is not a git clone; reinstall via install.sh.", file=sys.stderr)
        return 1
    if shutil.which("git") is None:
        print("Error: git is required for --update.", file=sys.stderr)
        return 1

    clean_env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("PYTHONHOME", "PYTHONPATH", "LD_LIBRARY_PATH")
    }
    head_before = subprocess.run(
        ["git", "-C", repo_dir, "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        env=clean_env,
    ).stdout.strip()

    pull = subprocess.run(["git", "-C", repo_dir, "pull", "--ff-only"], env=clean_env)
    if pull.returncode != 0:
        return pull.returncode

    head_after = subprocess.run(
        ["git", "-C", repo_dir, "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        env=clean_env,
    ).stdout.strip()

    if head_before == head_after:
        print("TFVIMS player is already up to date.")
        return 0

    changed = subprocess.run(
        ["git", "-C", repo_dir, "diff", "--name-only", head_before, head_after],
        capture_output=True,
        text=True,
        env=clean_env,
    ).stdout.splitlines()
    pip_cmd = [sys.executable, "-m", "pip", "install", "-q", "-e", repo_dir]
    if not any(f in ("pyproject.toml", "requirements.txt") for f in changed):
        pip_cmd.insert(5, "--no-deps")
    res = subprocess.run(pip_cmd, env=clean_env)
    if res.returncode == 0:
        print("TFVIMS player updated successfully!")
    return res.returncode


def main() -> None:
    migrate_legacy_config()
    parser = argparse.ArgumentParser(
        prog=APP_ID,
        description=f"{APP_NAME} — Transparent 60-FPS 2-pane ASCII TUI music player for YouTube & SoundCloud.",
    )
    parser.add_argument(
        "--client-id",
        default=None,
        help="Discord application client id (or DISCORD_CLIENT_ID / config.toml).",
    )
    parser.add_argument(
        "--no-rpc",
        action="store_true",
        help="Disable Discord Rich Presence entirely.",
    )
    parser.add_argument(
        "--theme",
        default="serpantinum",
        help="UI theme (default: serpantinum; also any built-in Textual theme).",
    )
    parser.add_argument(
        "--font-size",
        type=float,
        default=None,
        help="Auto-shrink terminal window font to micro-ASCII size on launch "
        "and restore on exit (default: TFVIMS_FONT_SIZE / MUSIC_PLAYER_FONT_SIZE / config.toml / 6.0pt; pass 0 or --no-zoom to disable).",
    )
    parser.add_argument(
        "--no-zoom",
        action="store_true",
        help="Keep original terminal font size on launch.",
    )
    parser.add_argument(
        "-w",
        "--window",
        action="store_true",
        help="Launch inside a dedicated micro-ASCII terminal window (6.0pt).",
    )
    parser.add_argument(
        "--art",
        choices=("ascii", "blocks", "braille", "hd"),
        default=None,
        help="Cover art style (default: ascii, or saved setting).",
    )
    parser.add_argument(
        "--viz-mode",
        choices=("bars", "mirror", "wave"),
        default=None,
        help="Spectrum visualizer style (default: bars, or saved setting).",
    )
    parser.add_argument(
        "--fps",
        choices=[24, 60],
        type=int,
        default=None,
        help="Target animation / cava frame rate (24 or 60; default: saved setting or 60).",
    )
    parser.add_argument(
        "--custom-cover",
        type=str,
        default=None,
        help="Import and enable a local image/GIF/WebP as custom ASCII cover.",
    )
    parser.add_argument(
        "--no-viz",
        action="store_true",
        help="Disable the 60-FPS spectrum visualizer.",
    )
    parser.add_argument(
        "--no-cover",
        action="store_true",
        help="Disable cover art.",
    )
    parser.add_argument(
        "--no-mpris",
        action="store_true",
        help="Disable D-Bus MPRIS2 integration.",
    )
    parser.add_argument(
        "--kitty-ui",
        action="store_true",
        help="Experimental mode: keep normal readable font, render ultra-fine micro-ASCII cover via Kitty Graphics, and enable smooth UI animations.",
    )
    parser.add_argument(
        "--update",
        action="store_true",
        help="Update TFVIMS player from GitHub and exit.",
    )
    args = parser.parse_args()

    if args.update:
        sys.exit(_self_update())

    if shutil.which("mpv") is None:
        print("Error: mpv is required but not found on PATH.", file=sys.stderr)
        sys.exit(1)

    from .term import TerminalZoom, spawn_hd_window

    resolved_font_size = _resolve_default_font_size() if args.font_size is None else args.font_size

    forward_args = [a for a in sys.argv[1:] if a not in ("-w", "--window")]
    if args.window and not _is_hd_win():
        if args.kitty_ui and args.font_size is None:
            print("Note: --kitty-ui keeps normal terminal font size; running inline.", file=sys.stderr)
        else:
            pt = resolved_font_size if (resolved_font_size and resolved_font_size > 0) else 6.0
            if spawn_hd_window(forward_args, font_size=pt):
                return
            print("Warning: could not spawn standalone terminal window, running inline.", file=sys.stderr)

    if args.no_zoom or resolved_font_size <= 0 or (args.kitty_ui and args.font_size is None):
        target_pt = None
    else:
        target_pt = resolved_font_size
    zoom = TerminalZoom(target_pt=target_pt)
    # If run inside an old Kitty instance started before `allow_remote_control yes`
    # was added to kitty.conf, automatically open a fresh 6.0pt Kitty window!
    if (
        zoom.failed_initial
        and target_pt is not None
        and zoom.backend == "kitty"
        and not _is_hd_win()
        and sys.stdout.isatty()
    ):
        if spawn_hd_window(forward_args, font_size=target_pt):
            return

    client_id = None if args.no_rpc else _resolve_client_id(args.client_id)

    from .app import MusicApp

    try:
        app = MusicApp(
            client_id=client_id,
            ytdl_path=_find_ytdlp(),
            theme=args.theme,
            viz=not args.no_viz,
            cover=not args.no_cover,
            mpris=not args.no_mpris,
            art_mode=args.art,
            viz_mode=args.viz_mode,
            zoom=zoom,
            raw_args=forward_args,
            fps_override=args.fps,
            custom_cover_path=args.custom_cover,
            kitty_ui=args.kitty_ui,
        )
    except RuntimeError as exc:
        zoom.restore()
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)

    try:
        app.run()
    finally:
        zoom.restore()


if __name__ == "__main__":
    main()
