#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BIN_DIR="${HOME}/.local/bin"
CFG_DIR="${HOME}/.config/bag-of-tricks"

mkdir -p "$BIN_DIR" "$CFG_DIR"
chmod +x "$REPO_DIR/bin/bag"
ln -sf "$REPO_DIR/bin/bag" "$BIN_DIR/bag"

if [[ ! -f "$CFG_DIR/config.json" ]]; then
  cp "$REPO_DIR/config.example.json" "$CFG_DIR/config.json"
  echo "Created starter config: $CFG_DIR/config.json (edit roots/hosts to match your setup)"
fi

if [[ "${1:-}" == "--systemd" ]]; then
  SYS_DIR="${HOME}/.config/systemd/user"
  mkdir -p "$SYS_DIR"
  cp "$REPO_DIR/systemd/bag-of-tricks-refresh.service" "$SYS_DIR/"
  cp "$REPO_DIR/systemd/bag-of-tricks-refresh.timer" "$SYS_DIR/"
  systemctl --user daemon-reload
  systemctl --user enable --now bag-of-tricks-refresh.timer
  echo "Enabled daily 04:15 AM low-I/O systemd timer (bag-of-tricks-refresh.timer)."
fi

echo "Installed: $BIN_DIR/bag"
echo "Run: bag refresh && bag bench"
echo "Optional, Python 3.11+: exact parsers for Rust, C, C++, shell, JS and TS (bag works without them):"
echo "  python3 -m pip install --user tree-sitter==0.27.0 tree-sitter-rust==0.24.2 tree-sitter-c==0.24.2 tree-sitter-cpp==0.23.4 tree-sitter-bash==0.25.1 tree-sitter-javascript==0.25.0 tree-sitter-typescript==0.23.2"
echo "  Add --break-system-packages if pip says the environment is externally managed."
