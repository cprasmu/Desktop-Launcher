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
| `requirements.txt` | Python packages |
| `.vscode/launch.json` | VS Code run/debug configurations (needs the Python extension) |
| `settings.json` | Calibrated fire time; created by `calibrate`, not committed |

## Development

- `bash run.command --dry-run` runs the panel with no launcher; the USB
  packets are printed in the terminal.
- In VS Code, open Run and Debug (⇧⌘D): there are configurations for the
  panel, a dry run, the terminal UI, listing devices, and `launcher.py` with
  arguments you type in.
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
