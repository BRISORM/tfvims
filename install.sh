#!/usr/bin/env bash
set -euo pipefail

# TFVIMS player one-command installer / updater for Linux
# Usage:
#   curl -fsSL https://raw.githubusercontent.com/<USER>/<REPO>/main/install.sh | bash
# Or with overrides:
#   TFVIMS_REPO="https://github.com/<USER>/<REPO>.git" bash install.sh

REPO_URL="${TFVIMS_REPO:-https://github.com/brisorm/tfvims.git}"
BRANCH="${TFVIMS_BRANCH:-main}"
INSTALL_DIR="${TFVIMS_DIR:-$HOME/.local/share/tfvims}"
BIN_DIR="$HOME/.local/bin"

say() { printf '\033[1;36m[tfvims]\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m[tfvims]\033[0m %s\n' "$*" >&2; }
die() { printf '\033[1;31m[tfvims]\033[0m %s\n' "$*" >&2; exit 1; }

install_system_deps() {
  local need_sys=()
  command -v mpv >/dev/null 2>&1 || need_sys+=(mpv)
  command -v git >/dev/null 2>&1 || need_sys+=(git)
  command -v python3 >/dev/null 2>&1 || need_sys+=(python3)
  command -v cava >/dev/null 2>&1 || true

  if command -v pacman >/dev/null 2>&1; then
    local pkgs=()
    command -v mpv >/dev/null 2>&1 || pkgs+=(mpv)
    command -v git >/dev/null 2>&1 || pkgs+=(git)
    command -v python3 >/dev/null 2>&1 || pkgs+=(python)
    command -v cava >/dev/null 2>&1 || pkgs+=(cava)
    if (( ${#pkgs[@]} > 0 )); then
      say "Installing Arch packages: ${pkgs[*]}"
      sudo pacman -S --needed --noconfirm "${pkgs[@]}"
    fi
  elif command -v apt-get >/dev/null 2>&1; then
    local pkgs=()
    command -v mpv >/dev/null 2>&1 || pkgs+=(mpv)
    command -v git >/dev/null 2>&1 || pkgs+=(git)
    command -v python3 >/dev/null 2>&1 || pkgs+=(python3)
    command -v cava >/dev/null 2>&1 || pkgs+=(cava)
    # Debian/Ubuntu split python3-venv out of base python3
    if ! python3 -m venv --help >/dev/null 2>&1; then
      pkgs+=(python3-venv)
    fi
    if (( ${#pkgs[@]} > 0 )); then
      say "Installing apt packages: ${pkgs[*]}"
      sudo apt-get update -qq
      sudo apt-get install -y "${pkgs[@]}"
    fi
  elif command -v dnf >/dev/null 2>&1; then
    local pkgs=()
    command -v mpv >/dev/null 2>&1 || pkgs+=(mpv)
    command -v git >/dev/null 2>&1 || pkgs+=(git)
    command -v python3 >/dev/null 2>&1 || pkgs+=(python3)
    command -v cava >/dev/null 2>&1 || pkgs+=(cava)
    if (( ${#pkgs[@]} > 0 )); then
      say "Installing dnf packages: ${pkgs[*]}"
      sudo dnf install -y "${pkgs[@]}"
    fi
  elif command -v zypper >/dev/null 2>&1; then
    local pkgs=()
    command -v mpv >/dev/null 2>&1 || pkgs+=(mpv)
    command -v git >/dev/null 2>&1 || pkgs+=(git)
    command -v python3 >/dev/null 2>&1 || pkgs+=(python3)
    if (( ${#pkgs[@]} > 0 )); then
      say "Installing zypper packages: ${pkgs[*]}"
      sudo zypper install -y "${pkgs[@]}"
    fi
  else
    warn "Unknown package manager. Make sure mpv, git, and python3 (+ venv) are installed."
  fi

  command -v mpv >/dev/null 2>&1 || die "mpv is required but could not be found."
  command -v git >/dev/null 2>&1 || die "git is required but could not be found."
  command -v python3 >/dev/null 2>&1 || die "python3 is required but could not be found."
}

sync_repo() {
  mkdir -p "$(dirname "$INSTALL_DIR")"
  if [[ -d "$INSTALL_DIR/.git" ]]; then
    say "Updating existing repo in $INSTALL_DIR..."
    git -C "$INSTALL_DIR" fetch --depth=1 origin "$BRANCH"
    git -C "$INSTALL_DIR" checkout -q "$BRANCH" 2>/dev/null || true
    git -C "$INSTALL_DIR" pull --ff-only origin "$BRANCH"
  else
    if [[ -e "$INSTALL_DIR" ]]; then
      rm -rf "$INSTALL_DIR"
    fi
    say "Cloning $REPO_URL into $INSTALL_DIR..."
    git clone --depth=1 --branch "$BRANCH" "$REPO_URL" "$INSTALL_DIR"
  fi
}

setup_venv() {
  say "Setting up Python virtualenv..."
  unset PYTHONHOME PYTHONPATH LD_LIBRARY_PATH || true
  if [[ ! -d "$INSTALL_DIR/.venv" ]]; then
    python3 -m venv "$INSTALL_DIR/.venv"
  fi
  "$INSTALL_DIR/.venv/bin/python" -m pip install --upgrade -q pip
  "$INSTALL_DIR/.venv/bin/python" -m pip install -q -e "$INSTALL_DIR"

  mkdir -p "$BIN_DIR"
  ln -sf "$INSTALL_DIR/.venv/bin/tfvims" "$BIN_DIR/tfvims"
  ln -sf "$INSTALL_DIR/.venv/bin/music-player" "$BIN_DIR/music-player"
}

ensure_path() {
  if [[ ":$PATH:" == *":$BIN_DIR:"* ]]; then
    return
  fi
  local line='export PATH="$HOME/.local/bin:$PATH"'
  for rc in "$HOME/.bashrc" "$HOME/.zshrc"; do
    if [[ -f "$rc" ]] && ! grep -qF '.local/bin' "$rc"; then
      printf '\n# Added by TFVIMS installer\n%s\n' "$line" >> "$rc"
      say "Added $BIN_DIR to PATH in $rc"
    fi
  done
  local fish_cfg="$HOME/.config/fish/config.fish"
  if command -v fish >/dev/null 2>&1; then
    mkdir -p "$(dirname "$fish_cfg")"
    if [[ ! -f "$fish_cfg" ]] || ! grep -qF '.local/bin' "$fish_cfg"; then
      printf '\n# Added by TFVIMS installer\nfish_add_path "$HOME/.local/bin"\n' >> "$fish_cfg"
      say "Added $BIN_DIR to PATH in $fish_cfg"
    fi
  fi
  warn "Open a new terminal (or run: export PATH=\"\$HOME/.local/bin:\$PATH\") before running tfvims."
}

install_system_deps
sync_repo
setup_venv
ensure_path

say "Done! Launch with:  tfvims --no-rpc"
say "To update later:    tfvims --update"
