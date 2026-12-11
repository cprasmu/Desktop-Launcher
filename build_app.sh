#!/bin/bash
# Builds "Missile Launcher.app": a self-contained Mac app (Python and every
# package inside), so it runs without this folder or .venv.
#
#   bash build_app.sh             build into dist/
#   bash build_app.sh --install   build, then copy to /Applications
#
# The app keeps its calibration in ~/Library/Application Support/Missile Launcher;
# the first build copies this folder's settings.json there.
cd "$(dirname "$0")" || exit 1
set -e

bash run.command setup >/dev/null 2>&1 || bash run.command setup
PY=.venv/bin/python
echo "Installing build tools..."
$PY -m pip install --quiet --disable-pip-version-check -r packaging/requirements-app.txt

[ -f packaging/AppIcon.icns ] || $PY packaging/make_icon.py

echo "Building (takes a minute)..."
$PY -m PyInstaller --noconfirm --clean --log-level WARN \
    --distpath dist --workpath build packaging/MissileLauncher.spec

APP="dist/Missile Launcher.app"
codesign --force --deep --sign - "$APP" 2>/dev/null  # ad-hoc signature for this Mac

SUPPORT="$HOME/Library/Application Support/Missile Launcher"
if [ -f settings.json ] && [ ! -f "$SUPPORT/settings.json" ]; then
    mkdir -p "$SUPPORT" && cp settings.json "$SUPPORT/settings.json"
    echo "Copied your calibration to $SUPPORT"
fi

if [ "$1" = "--install" ]; then
    rm -rf "/Applications/Missile Launcher.app"
    cp -R "$APP" /Applications/
    APP="/Applications/Missile Launcher.app"
fi

echo
echo "Built: $APP  ($(du -sh "$APP" | cut -f1))"
echo "Open it with:  open \"$APP\""
echo "Claude MCP config (or use Copy Claude MCP Config in the app's menu):"
echo "  \"command\": \"$(cd "$(dirname "$APP")" && pwd)/Missile Launcher.app/Contents/MacOS/Missile Launcher\", \"args\": [\"--mcp\"]"
