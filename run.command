#!/bin/bash
# Sets up a private Python environment the first time, then opens the
# missile launcher control panel. Examples:
#   bash run.command                 control panel in your browser
#   bash run.command --flip-tilt     control panel, up/down swapped
#   bash run.command ui              keyboard control inside Terminal
#   bash run.command list            show USB devices
#   bash run.command left 500        one-off command
#   bash run.command calibrate       time one shot so Fire fires one dart
cd "$(dirname "$0")" || exit 1

if [ ! -x .venv/bin/python ]; then
    echo "First run: setting up (needs internet, takes ~30s)..."
    python3 -m venv .venv || { echo "python3 not found - install Xcode Command Line Tools: xcode-select --install"; exit 1; }
    .venv/bin/pip install --quiet --upgrade pip
    .venv/bin/pip install --quiet -r requirements.txt || exit 1
fi

case "$1" in
    ui|list|up|down|left|right|fire|stop|calibrate) exec .venv/bin/python launcher.py "$@" ;;
    *) exec .venv/bin/python gui.py "$@" ;;
esac
