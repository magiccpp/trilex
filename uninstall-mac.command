#!/usr/bin/env bash
# Removes the macOS application. Your wordbook is kept unless you pass --all.
set -euo pipefail
APP_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/trilex"
rm -rf "$HOME/Applications/Thriauga.app"
if [ "${1:-}" = "--all" ]; then
    rm -rf "$APP_DIR"; echo "Removed everything, including your wordbook."
else
    rm -rf "$APP_DIR/venv" "$APP_DIR/trilex" "$APP_DIR/trilex.py"
    echo "Removed the application."
    echo "Kept your wordbook and dictionary in $APP_DIR"
    echo "Delete them too with: $0 --all"
fi
