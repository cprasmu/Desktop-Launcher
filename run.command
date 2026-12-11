#!/bin/bash
# Missile launcher: one entry point for everything. Double-click it in Finder
# to open the control panel, or run it from Terminal:
#
#   bash run.command                 control panel in your browser
#   bash run.command --dry-run       control panel, no launcher needed
#   bash run.command --flip-tilt     control panel, up/down swapped
#   bash run.command ui              keyboard control inside Terminal
#   bash run.command list            show USB devices
#   bash run.command left 500        one-off command (up/down/left/right/fire/stop)
#   bash run.command calibrate       time one shot so Fire fires one dart
#   bash run.command setup           install/update packages, register with Claude Code
#   bash run.command camera          add webcam support for Claude (camera_snapshot)
#   bash run.command mcp-test        check the Claude (MCP) server works, no launcher needed
#   bash run.command mcp             the MCP server itself (Claude starts this)
#
# Packages are installed into .venv/ on first run, and again whenever
# requirements.txt changes. Setup messages go to stderr, so they never mix
# with the MCP server's output.
cd "$(dirname "$0")" || exit 1
HERE="$(pwd)"
PY="$HERE/.venv/bin/python"
STAMP=".venv/.requirements-installed"

say() { echo "$@" >&2; }

ensure_env() {
    if [ ! -x "$PY" ]; then
        say "First run: setting up (needs internet, takes ~30s)..."
        python3 -m venv .venv >&2 || {
            say "python3 not found - install Xcode Command Line Tools: xcode-select --install"
            exit 1
        }
    fi
    if [ ! -f "$STAMP" ] || [ requirements.txt -nt "$STAMP" ]; then
        say "Installing Python packages..."
        "$PY" -m pip install --quiet --disable-pip-version-check --upgrade pip >&2
        "$PY" -m pip install --quiet --disable-pip-version-check -r requirements.txt >&2 || exit 1
        touch "$STAMP"
    fi
}

write_mcp_json() {
    # Registers the MCP server with Claude Code for this folder. Written with
    # full paths, so it is regenerated here rather than committed.
    cat > .mcp.json <<EOF
{
  "mcpServers": {
    "missile-launcher": {
      "command": "$PY",
      "args": ["$HERE/mcp_server.py"]
    }
  }
}
EOF
}

ensure_env

case "$1" in
    setup)
        write_mcp_json
        say "Ready. Claude Code in this folder will offer the 'missile-launcher' MCP server."
        say "Claude Desktop: add this to ~/Library/Application Support/Claude/claude_desktop_config.json"
        cat .mcp.json >&2
        ;;
    camera)
        "$PY" -m pip install --quiet --disable-pip-version-check opencv-python-headless >&2 || exit 1
        say "Camera support installed. Allow camera access for the app Claude runs in"
        say "(System Settings > Privacy & Security > Camera)."
        ;;
    mcp)
        shift; exec "$PY" mcp_server.py "$@" ;;
    mcp-test)
        shift; exec "$PY" mcp_test.py "$@" ;;
    ui|list|up|down|left|right|fire|stop|calibrate)
        exec "$PY" launcher.py "$@" ;;
    *)
        [ -f .mcp.json ] || write_mcp_json
        exec "$PY" gui.py "$@" ;;
esac
