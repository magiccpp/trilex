#!/usr/bin/env bash
# Thriauga installer for macOS (Intel and Apple silicon).
#
# Run it from a source checkout or an unpacked release archive:
#     bash install-mac.command
# It builds an isolated virtualenv and puts Thriauga.app in ~/Applications.
set -euo pipefail

APP_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/trilex"
BUNDLE="$HOME/Applications/Thriauga.app"
SRC="$(cd "$(dirname "$0")" && pwd)"

echo "Thriauga installer"
echo

# --- 1. Python ---------------------------------------------------------
# The python3 Apple ships with the command line tools is 3.9, which is too
# old, so look in the Homebrew and python.org locations as well as on PATH.
PY=""
for c in python3.13 python3.12 python3.11 python3.10 python3 \
         /usr/local/bin/python3 /opt/homebrew/bin/python3 \
         /Library/Frameworks/Python.framework/Versions/Current/bin/python3; do
    if command -v "$c" >/dev/null 2>&1; then
        v=$("$c" -c 'import sys;print(sys.version_info>=(3,10))' 2>/dev/null || echo False)
        [ "$v" = "True" ] && { PY="$(command -v "$c")"; break; }
    fi
done
if [ -z "$PY" ]; then
    echo "ERROR: Python 3.10 or newer is required but was not found."
    echo "  Homebrew:    brew install python@3.12"
    echo "  Otherwise:   https://www.python.org/downloads/macos/"
    exit 1
fi
echo "[1/5] Using $("$PY" -V) on $(uname -m), macOS $(sw_vers -productVersion)"

# --- 2. Application + virtualenv ---------------------------------------
echo "[2/5] Installing to $APP_DIR"
mkdir -p "$APP_DIR"
cp -R "$SRC/trilex" "$SRC/trilex.py" "$SRC/requirements.txt" "$APP_DIR/"
[ -f "$SRC/README.md" ] && cp "$SRC/README.md" "$APP_DIR/"
[ -f "$SRC/trilex.png" ] && cp "$SRC/trilex.png" "$APP_DIR/"

"$PY" -m venv "$APP_DIR/venv"
echo "[3/5] Installing dependencies (this downloads ~250 MB)"
"$APP_DIR/venv/bin/pip" install --quiet --upgrade pip
# pip picks the newest Qt this macOS version can run; an older Mac simply
# gets an older PySide6.
"$APP_DIR/venv/bin/pip" install --quiet -r "$APP_DIR/requirements.txt"

# --- 3. Bundled dictionary + media (full package only) -----------------
DATA_DIR="${TRILEX_DATA:-$APP_DIR}"
BUNDLED=0
if [ -d "$SRC/data" ] && [ -f "$SRC/data/dict.db.xz" ]; then
    echo "[4/5] Installing bundled dictionary and media to $DATA_DIR"
    mkdir -p "$DATA_DIR"
    for f in media-images.db media-audio.db; do
        [ -f "$SRC/data/$f" ] && cp "$SRC/data/$f" "$DATA_DIR/"
    done
    echo "      unpacking dict.db (this takes a minute)"
    "$APP_DIR/venv/bin/python" - "$SRC/data/dict.db.xz" "$DATA_DIR/dict.db" <<'PY'
import lzma, os, shutil, sys
src, dst = sys.argv[1], sys.argv[2]
tmp = dst + ".part"
with lzma.open(src, "rb") as i, open(tmp, "wb") as o:
    shutil.copyfileobj(i, o, 1 << 20)
os.replace(tmp, dst)
PY
    BUNDLED=1
else
    echo "[4/5] No bundled data; the dictionary is downloaded on first launch"
fi

# --- 4. Thriauga.app ---------------------------------------------------
# A minimal bundle whose executable starts the virtualenv's Python, so the
# app shows up in Launchpad and Spotlight and can be kept in the Dock.
echo "[5/5] Creating $BUNDLE"
rm -rf "$BUNDLE"
mkdir -p "$BUNDLE/Contents/MacOS" "$BUNDLE/Contents/Resources"
VERSION=$("$APP_DIR/venv/bin/python" -c \
    "import sys; sys.path.insert(0, '$APP_DIR'); import trilex; print(trilex.__version__)")
cat > "$BUNDLE/Contents/MacOS/Thriauga" <<LAUNCH
#!/bin/bash
exec "$APP_DIR/venv/bin/python" "$APP_DIR/trilex.py" "\$@"
LAUNCH
chmod +x "$BUNDLE/Contents/MacOS/Thriauga"

ICON_KEY=""
if [ -f "$APP_DIR/trilex.png" ] && command -v iconutil >/dev/null 2>&1; then
    SET="$(mktemp -d)/trilex.iconset"
    mkdir -p "$SET"
    for s in 16 32 128 256; do
        sips -z $s $s "$APP_DIR/trilex.png" --out "$SET/icon_${s}x${s}.png" >/dev/null
        sips -z $((s*2)) $((s*2)) "$APP_DIR/trilex.png" --out "$SET/icon_${s}x${s}@2x.png" >/dev/null
    done
    if iconutil -c icns "$SET" -o "$BUNDLE/Contents/Resources/trilex.icns" 2>/dev/null; then
        ICON_KEY="<key>CFBundleIconFile</key><string>trilex</string>"
    fi
fi

cat > "$BUNDLE/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key><string>Thriauga</string>
  <key>CFBundleDisplayName</key><string>Þríauga</string>
  <key>CFBundleIdentifier</key><string>io.xiaodong.thriauga.desktop</string>
  <key>CFBundleExecutable</key><string>Thriauga</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>$VERSION</string>
  <key>CFBundleVersion</key><string>$VERSION</string>
  <key>NSHighResolutionCapable</key><true/>
  <key>LSApplicationCategoryType</key><string>public.app-category.reference</string>
  $ICON_KEY
</dict>
</plist>
PLIST

echo
echo "Done. Open Thriauga from Launchpad or Spotlight, or run:"
echo "    open \"$BUNDLE\""
echo
if [ "$BUNDLED" = 1 ]; then
    echo "The dictionary, images and audio are installed. Nothing more to download."
else
    echo "On first launch it downloads the dictionary (about 212 MB)."
fi
echo "To remove it:  bash \"$SRC/uninstall-mac.command\""
