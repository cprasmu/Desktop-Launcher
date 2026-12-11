# USB Missile Launcher control

Drive an old USB foam-dart launcher from a Mac: a control panel in the browser
with live webcam aiming, plus a command-line tool.

Built and tested with a **Tenx USB Missile Launcher** (`1130:0202`) and a
**Logitech C920e** webcam (`046d:08b6`) mounted on top of it. The code also
knows three other common launchers (see [Supported launchers](#supported-launchers)),
but those have not been tested.

## Quick start

1. Put three AA batteries in the launcher. They drive the motors; USB only
   powers the electronics.
2. Plug in the launcher (and the webcam, if you have one).
3. Run:

   ```
   bash run.command
   ```

   The first run creates a private Python environment in `.venv/` (it needs
   internet and takes about 30 seconds). Then the control panel opens in
   your browser at `http://127.0.0.1:8765/`. Allow camera access when the
   browser asks.
4. Calibrate firing once, so that one press fires one dart
   (see [Calibrating the fire time](#calibrating-the-fire-time)).

Requires macOS with Python 3 (`xcode-select --install` provides it). It
should also work on Linux.

## The control panel

| Control | What it does |
|---|---|
| Arrow pad / arrow keys / WASD+Z | Aim while held |
| Long left / Long right, Shift+← / Shift+→ | Turn for the chosen time (0.75–5 s), then stop |
| Stop / S / Enter / Esc | Stop everything, including a running aim |
| Fire / Space | Fire one dart |
| Fire all | Fire every dart left |
| Reload / R | Reset the dart count after reloading |
| Latch movement | One click on a direction keeps it moving until Stop |
| Flip up/down, Flip left/right | Use if a direction is reversed |
| Reconnect | Look for the launcher again |

### Camera aiming

- **Click** anything in the picture to aim at it.
- **Shift+click** to set the crosshair. The camera sits above the barrels,
  so fire a dart, then Shift+click where it landed. From then on the
  launcher aims the darts, not the camera.
- **Camera feedback** (on by default): the launcher moves in steps and
  checks the picture after each one, until the clicked spot is under the
  crosshair. It usually takes 2–4 steps. A green box shows the spot being
  tracked. It stops with a message if the launcher turns the wrong way (use
  the Flip buttons), hits the end of its travel, or loses the picture.
- With Camera feedback off, a click makes one timed move. It's quicker but
  less accurate.
- **Pan / Tilt** set how many seconds of turning sweep one full picture
  width or height. With Camera feedback on they tune themselves, and keep
  doing so as the batteries run down.
- **Fire when aimed** fires one dart when an aim finishes.

The crosshair, speeds and camera choice are saved in the browser.

## Command line

```
bash run.command list            # list USB devices; marks a known launcher
bash run.command left 500        # move for 500 ms (up / down / left / right)
bash run.command fire [n]        # fire n darts (default 1)
bash run.command stop
bash run.command ui              # keyboard control inside the terminal
bash run.command calibrate       # time one shot and save it
bash run.command setup           # install/update packages, register with Claude Code
bash run.command camera          # webcam support for Claude's camera_snapshot
bash run.command mcp-test        # check the Claude (MCP) server, no launcher needed
```

Options go before the command, and also work for the panel:

| Option | Meaning |
|---|---|
| `--flip-tilt`, `--flip-pan` | Swap up/down or left/right |
| `--fire-time SECONDS` | Motor time for one shot (default: calibrated value, else 4.5) |
| `--missiles N` | Darts loaded (default: the model's count) |
| `--model NAME --vid 0x.. --pid 0x..` | Use a known protocol for a re-badged launcher |
| `--backend auto\|hid\|libusb` | How to reach the USB device (default `auto`) |
| `--dry-run` | Print the USB packets instead of sending them; no launcher needed |
| `--port N`, `--no-browser` | Panel only: server port, and don't open a browser |

## Letting Claude control it (MCP)

`mcp_server.py` is an [MCP](https://modelcontextprotocol.io) server, so Claude
can aim and fire the launcher. Its tools: `launcher_status`, `move`
(direction + seconds), `aim` (up to 4 moves, optionally then fire), `fire`
(count), `stop`, `reload`, `flip_direction`, `reconnect`, `list_usb_devices`
and `camera_snapshot`. Each tool returns once the motion or shot is over.

- **Claude Code**: run `bash run.command setup` once. It writes `.mcp.json`
  with this folder's paths (run it again if you move the folder). Start
  Claude Code here and approve the `missile-launcher` server when asked.
- **Claude Desktop**: `setup` also prints the entry to add under `mcpServers` in
  `~/Library/Application Support/Claude/claude_desktop_config.json` and
  restart the app.

`bash run.command mcp-test` starts the server the way Claude does and calls
each tool in dry-run mode; `.venv/bin/python mcp_test.py --real` checks the
real launcher with two small moves (it never fires). Add `"--dry-run"` to
`args` in `.mcp.json` to let Claude play without a launcher.

macOS lets one program at a time open the launcher. If the control panel is
running, the MCP server sends its commands through the panel, so you can
watch them there. Otherwise it opens the launcher itself and lets go after
8 idle seconds; if the panel then says it can't find the launcher, wait a
moment and press Reconnect.

`camera_snapshot` lets Claude see through the webcam. It needs
`bash run.command camera`, and camera access for the
app Claude runs in (System Settings › Privacy & Security › Camera). Use
`--camera N` in `args` if the launcher's webcam isn't camera 0.

## Mac app

`bash build_app.sh` builds **Missile Launcher.app** in `dist/` (about 120 MB):
Python and every package are inside, so it runs without this folder,
`.venv/` or Xcode tools. `bash build_app.sh --install` also copies it to
/Applications. In VS Code: Terminal › Run Task › Build Mac app.

- Opening it puts a target icon in the menu bar and opens the control panel
  in your browser. There's no Dock icon; open the app again, or choose Open
  Control Panel from the menu, to bring the panel back.
- The menu shows the launcher and darts left, and has Reconnect Launcher,
  Calibrate Fire Time… (opens Terminal), Copy Claude MCP Config and Quit. The
  panel's Quit button also quits the app.
- The app keeps its fire time in `~/Library/Application Support/Missile
  Launcher/settings.json`. The first build copies this folder's calibration
  there.
- For Claude, the app's own executable is the MCP server: command
  `/Applications/Missile Launcher.app/Contents/MacOS/Missile Launcher`, args
  `["--mcp"]`. Copy Claude MCP Config puts that on the clipboard. Webcam
  support is bundled. While the app runs, Claude's commands go through it.
- The same executable also takes the command-line commands, e.g.
  `".../Missile Launcher" list` or `... calibrate`.
- `python3 mcp_test.py --app` checks the built app's MCP server.
- The app is signed only for this Mac. On another Mac, right-click it and
  choose Open the first time.

## Calibrating the fire time

The launcher gives no signal when a dart leaves, so firing is timed: the
fire motor runs for a set time and then stops. If that time is too long, one
press fires several darts. If it's too short, none.

```
bash run.command calibrate
```

Load all the darts and point the launcher somewhere safe. Press Enter to
start the motor, then press Enter each time a dart flies out. The time
between shots, plus a margin, is saved to `settings.json`. Restart the
panel to use it.

Calibrate again after changing batteries: weaker batteries make the motors
slower. Rechargeable cells (1.2 V) are about 20% slower than alkaline
(1.5 V).

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| `Access denied (insufficient permissions)` | macOS's HID driver owns the launcher, so raw USB is blocked. The default `auto` backend already uses HID on macOS; don't force `--backend libusb`. |
| `HID write failed` / "could not open HID device" | Another copy of the program is holding the launcher. Quit other panels or terminal sessions. |
| Launcher keeps disconnecting for a moment | It drops off USB briefly when the motors run. The code reconnects and retries by itself. If it happens often, try fresh batteries, or plug it straight into the Mac or a powered hub, not a bus-powered USB-C adapter (especially one also running the webcam). |
| Moves work but Fire does nothing | The fire mechanism is jammed or the batteries are flat. Unplug, remove the darts, check the barrels and the air chamber, and turn the plunger by hand. |
| One press fires all the darts | The fire time is too long: run `calibrate`. |
| Camera picture is black | Allow camera access for the page, and for the browser in System Settings › Privacy & Security › Camera. |
| Aiming overshoots or "chases" | The camera lags behind the motors. Try again after the Pan/Tilt values have settled. If it persists, raise `settleMs` in `TRK` in `gui.py`. |

## Files

| File | Purpose |
|---|---|
| `run.command` | Sets up `.venv/` on first run, then starts the panel or a command-line action |
| `gui.py` | Local web server and the control panel page, including the camera tracking (JavaScript) |
| `launcher.py` | USB protocols, transports (HID, libusb, dry run), the command-line tool and calibration |
| `mcp_server.py` | MCP server so Claude can control the launcher |
| `mcp_test.py` | Smoke test for the MCP server |
| `.mcp.json` | Registers the MCP server with Claude Code; written by `setup`, not committed |
| `.vscode/` | Run configurations, setup tasks and the Python interpreter for VS Code |
| `app.py` | Entry point of the Mac app: menu bar item, MCP and command-line modes |
| `build_app.sh`, `packaging/` | Build the Mac app (PyInstaller spec, icon, build-only packages) |
| `requirements.txt` | Python packages |
| `.vscode/launch.json` | VS Code run/debug configurations (needs the Python extension) |
| `settings.json` | Calibrated fire time; created by `calibrate`, not committed |

## Development

- `bash run.command --dry-run` runs the panel with no launcher; the USB
  packets are printed in the terminal.
- In VS Code, open Run and Debug (⇧⌘D) and press F5. There are
  configurations for the panel (real or dry run), the terminal UI,
  calibration, listing devices, `launcher.py` with arguments you type in, and
  the MCP server test (dry run or real launcher). Each one runs the Setup
  task first, so a fresh copy installs its packages on the first run.
- Terminal › Run Task has Setup, Install camera support, Test MCP server
  and Open control panel. ⇧⌘B opens the panel.
- The panel only listens on `127.0.0.1` and rejects requests from other
  sites.

### How it talks to the launcher

Each action is sent as USB HID `SET_REPORT` messages. For the Tenx model that
is two 8-byte `USBC` header reports to interface 1, then a 64-byte command
report to interface 0:
`[0, left, right, up, down, fire, 8, 8, 0…]`. The motor keeps running until a
stop command, so every move and shot is a command followed by a timed stop.
On macOS the reports go through `hidapi`; on Linux through `pyusb`, after
detaching the kernel driver.

### Supported launchers

| USB ID | Launcher | Darts | Tested |
|---|---|---|---|
| `1130:0202` | Tenx USB Missile Launcher | 3 | Yes |
| `0a81:0701` | Dream Cheeky / Dream Link USB Missile Launcher | 3 | No |
| `1941:8021` | Dream Cheeky Circus Cannon type | 3 | No |
| `2123:1010` | Dream Cheeky Thunder / Storm | 4 | No |

Foam darts only. Don't aim at faces or animals.
