#!/usr/bin/env python3
"""
USB missile launcher controller for macOS (works on Linux too).

Supports the common old "foam missile" launchers:
  0x0a81:0x0701  Dream Cheeky / Dream Link "USB Missile Launcher"   (3 missiles)
  0x1130:0x0202  Tenx "USB Missile Launcher" (M&S, green/black etc.)  (3 missiles)
  0x1941:0x8021  Dream Cheeky "Circus Cannon" style                  (3 missiles)
  0x2123:0x1010  Dream Cheeky "Thunder" / "Storm"                     (4 missiles)

Usage:
  python3 launcher.py                 interactive keyboard control (default)
  python3 launcher.py list            list USB devices, mark any launcher found
  python3 launcher.py left 500        move left for 500 ms (up/down/left/right)
  python3 launcher.py fire [n]        fire n missiles (default 1)
  python3 launcher.py stop
  python3 launcher.py calibrate       time one shot and save it as the fire time

Options (put before the command):
  --flip-tilt / --flip-pan   swap up/down or left/right if yours is reversed
  --fire-time SECONDS        how long one fire cycle takes (default: saved by
                             calibrate, else 4.5)
  --missiles N               missiles loaded (default: model's count)
  --model NAME               force a protocol: dreamlink, tenx, circus, thunder
  --vid 0xVVVV --pid 0xPPPP  use with --model for a re-badged launcher
  --backend auto|libusb|hid  USB access method (default auto)
  --dry-run                  print the USB packets instead of sending them

On macOS the launcher is reached through the system HID driver (hidapi); raw
libusb access is refused there because that driver owns the device.
"""

import argparse
import os
import sys
import threading
import time


def _bind_hid_to_main_thread():
    """On macOS, hidapi attaches its IOHIDManager to the run loop of the
    thread that first uses it. If that thread later exits (a web request
    thread, or a worker thread in the MCP server), the next open or
    enumerate crashes the whole process with SIGTRAP inside
    CFRunLoopAddSource. Starting hidapi here, on the main thread, which lives
    as long as the program, avoids that."""
    if sys.platform != "darwin" or threading.current_thread() is not threading.main_thread():
        return
    try:
        import hid
        hid.enumerate(0xFFFF, 0xFFFF)  # matches nothing; just initialises hidapi
    except Exception:
        pass


_bind_hid_to_main_thread()

# --------------------------------------------------------------------------
# Protocols
# --------------------------------------------------------------------------

UP, DOWN, LEFT, RIGHT = "up", "down", "left", "right"


class Protocol:
    name = "base"
    title = "Unknown"
    missiles = 3
    hid_ok = True  # can be driven through the OS HID driver as a fallback

    def packets(self, action):
        """Return list of (wValue, wIndex, bytes) control transfers for an action.
        action is one of up/down/left/right/stop/fire."""
        raise NotImplementedError


class DreamLink(Protocol):
    # 0x0a81:0x0701 - one byte SET_REPORT, wValue 0x0200
    name, title, missiles = "dreamlink", "Dream Cheeky / Dream Link USB Missile Launcher", 3
    CODES = {DOWN: 0x01, UP: 0x02, LEFT: 0x04, RIGHT: 0x08, "fire": 0x10, "stop": 0x20}

    def packets(self, action):
        return [(0x0200, 0, bytes([self.CODES[action]]))]


class Thunder(Protocol):
    # 0x2123:0x1010 - 8 byte report, first byte 0x02 = move/fire command
    name, title, missiles = "thunder", "Dream Cheeky Thunder / Storm", 4
    CODES = {DOWN: 0x01, UP: 0x02, LEFT: 0x04, RIGHT: 0x08, "fire": 0x10, "stop": 0x20}

    def packets(self, action):
        return [(0, 0, bytes([0x02, self.CODES[action], 0, 0, 0, 0, 0, 0]))]

    def led(self, on):
        return [(0, 0, bytes([0x03, 1 if on else 0, 0, 0, 0, 0, 0, 0]))]


class Circus(Protocol):
    # 0x1941:0x8021 - least documented of the four; codes from community notes
    name, title, missiles = "circus", "Dream Cheeky Circus Cannon type", 3
    CODES = {UP: 0x01, DOWN: 0x02, LEFT: 0x04, RIGHT: 0x08, "fire": 0x10, "stop": 0x00}

    def packets(self, action):
        return [(0x0200, 0, bytes([self.CODES[action], 0, 0, 0, 0, 0, 0, 0]))]


class Tenx(Protocol):
    # 0x1130:0x0202 - two "USBC" header packets to interface 1, then a 64 byte
    # command packet to interface 0
    name, title, missiles = "tenx", "Tenx USB Missile Launcher", 3
    hid_ok = True  # macOS: HID driver owns both interfaces; output reports match the descriptors
    HEAD_A = bytes([85, 83, 66, 67, 0, 0, 4, 0])
    HEAD_B = bytes([85, 83, 66, 67, 0, 64, 2, 0])
    CODES = {
        "stop":  [0, 0, 0, 0, 0, 0],
        LEFT:    [0, 1, 0, 0, 0, 0],
        RIGHT:   [0, 0, 1, 0, 0, 0],
        UP:      [0, 0, 0, 1, 0, 0],
        DOWN:    [0, 0, 0, 0, 1, 0],
        "fire":  [0, 0, 0, 0, 0, 1],
    }

    def packets(self, action):
        body = bytes(self.CODES[action] + [8, 8] + [0] * 56)  # 64 bytes
        return [(0x0002, 1, self.HEAD_A), (0x0002, 1, self.HEAD_B), (0x0002, 0, body)]


KNOWN = {
    (0x0a81, 0x0701): DreamLink,
    (0x1130, 0x0202): Tenx,
    (0x1941, 0x8021): Circus,
    (0x2123, 0x1010): Thunder,
}
BY_NAME = {cls.name: cls for cls in KNOWN.values()}

# --------------------------------------------------------------------------
# Saved settings (written by "calibrate")
# --------------------------------------------------------------------------

if getattr(sys, "frozen", False):
    # Inside the Mac app the code folder is read-only: keep settings per user.
    SETTINGS_DIR = os.path.expanduser("~/Library/Application Support/Missile Launcher")
else:
    SETTINGS_DIR = os.path.dirname(os.path.abspath(__file__))
SETTINGS_FILE = os.path.join(SETTINGS_DIR, "settings.json")


def load_settings():
    import json
    try:
        with open(SETTINGS_FILE) as f:
            return json.load(f)
    except Exception:
        return {}


def save_settings(**kw):
    import json
    s = load_settings()
    s.update(kw)
    os.makedirs(SETTINGS_DIR, exist_ok=True)
    with open(SETTINGS_FILE, "w") as f:
        json.dump(s, f, indent=2)


def default_fire_time():
    return float(load_settings().get("fire_time", 4.5))

# --------------------------------------------------------------------------
# USB transports
# --------------------------------------------------------------------------


class TransportError(Exception):
    pass


def _libusb_backend():
    """Find libusb: bundled wheel first, then Homebrew, then system."""
    import usb.backend.libusb1 as libusb1
    try:
        import libusb_package
        be = libusb_package.get_libusb1_backend()
        if be is not None:
            return be
    except Exception:
        pass
    for p in ("/opt/homebrew/lib/libusb-1.0.dylib", "/usr/local/lib/libusb-1.0.dylib"):
        if os.path.exists(p):
            be = libusb1.get_backend(find_library=lambda _x, p=p: p)
            if be is not None:
                return be
    return libusb1.get_backend()


class LibUSBTransport:
    kind = "libusb"

    def __init__(self, vid, pid):
        try:
            import usb.core
        except ImportError:
            raise TransportError("pyusb not installed (pip install pyusb libusb-package)")
        backend = _libusb_backend()
        if backend is None:
            raise TransportError("libusb library not found (pip install libusb-package)")
        self.dev = usb.core.find(idVendor=vid, idProduct=pid, backend=backend)
        if self.dev is None:
            raise TransportError("launcher %04x:%04x not found via libusb" % (vid, pid))
        # On Linux the kernel HID driver must let go. On macOS we can't (and
        # don't need to): control transfers on endpoint 0 still go through.
        if sys.platform.startswith("linux"):
            for i in (0, 1):
                try:
                    if self.dev.is_kernel_driver_active(i):
                        self.dev.detach_kernel_driver(i)
                except Exception:
                    pass
            try:
                self.dev.set_configuration()
            except Exception:
                pass

        self._configured = sys.platform.startswith("linux")

    def send(self, wvalue, windex, data):
        try:
            self.dev.ctrl_transfer(0x21, 0x09, wvalue, windex, data, timeout=1000)
            return
        except Exception as e:
            first_error = e
        # Some launchers want a SET_CONFIGURATION first; try that once.
        if not self._configured:
            self._configured = True
            try:
                self.dev.set_configuration()
                self.dev.ctrl_transfer(0x21, 0x09, wvalue, windex, data, timeout=1000)
                return
            except Exception:
                pass
        raise TransportError("USB write failed: %s" % first_error)

    def close(self):
        try:
            import usb.util
            usb.util.dispose_resources(self.dev)
        except Exception:
            pass


class HIDTransport:
    """Uses the OS HID driver (IOHIDManager on macOS). Sends output reports,
    which the OS turns into the same SET_REPORT control transfer."""
    kind = "hid"

    def __init__(self, vid, pid):
        try:
            import hid
        except ImportError:
            raise TransportError("hidapi not installed (pip install hidapi)")
        self.hid = hid
        self.vid, self.pid = vid, pid
        self.devs = {}
        self._open()

    def _open(self, attempts=5):
        """Open every HID interface of the launcher. macOS opens HID devices
        exclusively, so if another program (or a crashed earlier run) has it,
        opening fails for a moment: retry a few times."""
        self.close()
        last = None
        for i in range(attempts):
            infos = self.hid.enumerate(self.vid, self.pid)
            if not infos:
                last = "launcher %04x:%04x not found via HID" % (self.vid, self.pid)
            else:
                devs = {}
                try:
                    for info in infos:
                        iface = info.get("interface_number", 0)
                        if iface in devs:
                            continue
                        d = self.hid.device()
                        d.open_path(info["path"])
                        devs[iface] = d
                    self.devs = devs
                    self.default = devs[min(devs)]
                    return
                except Exception as e:
                    for d in devs.values():
                        try:
                            d.close()
                        except Exception:
                            pass
                    last = ("could not open HID device (%s). Is another copy of the "
                            "launcher program running? Close it and try again." % e)
            time.sleep(0.2 * (i + 1))
        raise TransportError(last)

    def _write(self, windex, data):
        d = self.devs.get(windex, self.default)
        # leading 0x00 = "no report ID"
        try:
            n = d.write(bytes([0]) + bytes(data))
        except Exception as e:
            raise TransportError("HID write to interface %d failed: %s" % (windex, e))
        if n is None or n < 0:
            try:
                why = d.error()
            except Exception:
                why = None
            raise TransportError("HID write to interface %d failed%s"
                                 % (windex, ": %s" % why if why else ""))

    def send(self, wvalue, windex, data):
        try:
            self._write(windex, data)
        except TransportError:
            # The handle went stale (device re-enumerated, slept, or another
            # program took it). Reopen once and retry before giving up.
            self._open()
            self._write(windex, data)

    def close(self):
        for d in self.devs.values():
            try:
                d.close()
            except Exception:
                pass
        self.devs = {}


class DryRunTransport:
    kind = "dry-run"

    def __init__(self, vid, pid):
        print("[dry-run] pretending %04x:%04x is connected" % (vid, pid))

    def send(self, wvalue, windex, data):
        print("[dry-run] SET_REPORT wValue=0x%04x wIndex=%d data=%s"
              % (wvalue, windex, " ".join("%02x" % b for b in data[:16])
                 + (" ..." if len(data) > 16 else "")))

    def close(self):
        pass


def list_usb_devices():
    """Return [(vid, pid, description)] for every USB device we can see."""
    out = []
    try:
        import usb.core
        be = _libusb_backend()
        if be is not None:
            for d in usb.core.find(find_all=True, backend=be):
                desc = ""
                try:
                    desc = " ".join(x for x in (d.manufacturer, d.product) if x)
                except Exception:
                    pass
                out.append((d.idVendor, d.idProduct, desc))
            return out
    except Exception:
        pass
    try:
        import hid
        seen = set()
        for info in hid.enumerate():
            key = (info["vendor_id"], info["product_id"])
            if key in seen:
                continue
            seen.add(key)
            desc = " ".join(x for x in (info.get("manufacturer_string"),
                                        info.get("product_string")) if x)
            out.append((key[0], key[1], desc))
    except Exception:
        pass
    return out


def find_launcher(args):
    """Work out which launcher is attached. Returns (vid, pid, Protocol class)."""
    if args.model:
        cls = BY_NAME[args.model]
        if args.vid is not None and args.pid is not None:
            return args.vid, args.pid, cls
        for (v, p), c in KNOWN.items():
            if c is cls:
                return v, p, cls
    if args.dry_run:
        return 0x0a81, 0x0701, DreamLink
    for vid, pid, _desc in list_usb_devices():
        if (vid, pid) in KNOWN:
            return vid, pid, KNOWN[(vid, pid)]
    return None


def open_transport(vid, pid, proto, args):
    if args.dry_run:
        return DryRunTransport(vid, pid)
    order = {"libusb": [LibUSBTransport], "hid": [HIDTransport],
             "auto": ([HIDTransport, LibUSBTransport] if sys.platform == "darwin"
                      else [LibUSBTransport, HIDTransport])}[args.backend]
    if not proto.hid_ok:
        order = [t for t in order if t is not HIDTransport] or [LibUSBTransport]
    errors = []
    for T in order:
        try:
            t = T(vid, pid)
            # Probe with a harmless STOP so a broken path fails now, not mid-game
            for pkt in proto.packets("stop"):
                t.send(*pkt)
            return t
        except TransportError as e:
            errors.append("%s: %s" % (T.kind, e))
    raise TransportError("could not talk to the launcher:\n  " + "\n  ".join(errors))


# --------------------------------------------------------------------------
# Launcher
# --------------------------------------------------------------------------


class Launcher:
    def __init__(self, proto, transport, flip_tilt=False, flip_pan=False):
        self.proto = proto
        self.t = transport
        self.swap = {}
        if flip_tilt:
            self.swap.update({UP: DOWN, DOWN: UP})
        if flip_pan:
            self.swap.update({LEFT: RIGHT, RIGHT: LEFT})

    def _do(self, action):
        action = self.swap.get(action, action)
        for pkt in self.proto.packets(action):
            self.t.send(*pkt)

    def move(self, direction):
        self._do(direction)

    def stop(self):
        self._do("stop")

    def fire(self):
        self._do("fire")

    def led(self, on):
        if hasattr(self.proto, "led"):
            for pkt in self.proto.led(on):
                self.t.send(*pkt)

    def close(self):
        try:
            self.stop()
        finally:
            self.t.close()


# --------------------------------------------------------------------------
# Interactive keyboard UI (curses)
# --------------------------------------------------------------------------

HELP = [
    "Arrows / WASD   aim (hold to keep moving)",
    "Space / F       fire one missile",
    "X               fire everything left",
    "S / Enter       stop",
    "M               switch hold / latch movement",
    "T / P           flip tilt / pan direction",
    "R               reload (reset missile count)",
    "Q / Esc         quit",
]


def run_ui(launcher, args, model_title):
    import curses

    def main(scr):
        curses.curs_set(0)
        scr.nodelay(True)
        scr.keypad(True)
        try:
            curses.use_default_colors()
        except Exception:
            pass

        # S is stop, so "down" for the letter keys is Z. Arrows are easiest.
        keymap = {
            curses.KEY_UP: UP, curses.KEY_DOWN: DOWN,
            curses.KEY_LEFT: LEFT, curses.KEY_RIGHT: RIGHT,
            ord("w"): UP, ord("a"): LEFT, ord("d"): RIGHT, ord("z"): DOWN,
            ord("W"): UP, ord("A"): LEFT, ord("D"): RIGHT, ord("Z"): DOWN,
        }

        moving = None          # current direction or None
        deadline = 0.0         # hold mode: stop when no key repeat by then
        latch = False
        firing_until = 0.0
        fire_queue = 0
        missiles = args.missiles
        status = "Ready"
        flip_tilt, flip_pan = args.flip_tilt, args.flip_pan

        def safe(fn, *a):
            nonlocal status
            try:
                fn(*a)
                return True
            except TransportError as e:
                status = "USB error: %s" % e
                return False

        def draw():
            scr.erase()
            h, w = scr.getmaxyx()
            lines = [
                "USB MISSILE LAUNCHER  -  %s  (%s)" % (model_title, launcher.t.kind),
                "",
                "Missiles: %s%s" % ("[*] " * missiles, "[ ] " * max(0, args.missiles - missiles)),
                "Moving:   %s" % (moving.upper() if moving else "-"),
                "Mode:     %s" % ("LATCH (keeps moving until S)" if latch else "HOLD (move while key held)"),
                "Flipped:  tilt=%s pan=%s" % ("yes" if flip_tilt else "no", "yes" if flip_pan else "no"),
                "State:    %s" % ("FIRING..." if time.time() < firing_until else status),
                "",
            ] + HELP
            for i, line in enumerate(lines[: h - 1]):
                try:
                    scr.addstr(i, 0, line[: w - 1],
                               curses.A_BOLD if i == 0 else curses.A_NORMAL)
                except curses.error:
                    pass
            scr.refresh()

        def set_flips():
            launcher.swap = {}
            if flip_tilt:
                launcher.swap.update({UP: DOWN, DOWN: UP})
            if flip_pan:
                launcher.swap.update({LEFT: RIGHT, RIGHT: LEFT})

        def start_fire():
            nonlocal firing_until, missiles, status, moving
            if missiles <= 0:
                status = "Out of missiles - reload and press R"
                return
            if moving:
                safe(launcher.stop)
                moving = None
            if safe(launcher.fire):
                firing_until = time.time() + args.fire_time
                missiles -= 1

        last_draw = 0.0
        while True:
            now = time.time()
            key = scr.getch()

            if key in (ord("q"), ord("Q"), 27):
                break
            elif key in keymap and time.time() >= firing_until:
                d = keymap[key]
                if d != moving:
                    if safe(launcher.move, d):
                        moving = d
                        status = "Moving %s" % d
                    deadline = now + args.hold_delay   # wait for key-repeat to kick in
                else:
                    deadline = now + args.repeat_gap
            elif key in (ord(" "), ord("f"), ord("F")):
                if now >= firing_until:
                    start_fire()
            elif key in (ord("x"), ord("X")):
                if now >= firing_until and missiles > 0:
                    fire_queue = missiles - 1
                    start_fire()
            elif key in (ord("s"), ord("S"), 10, 13, curses.KEY_ENTER):
                safe(launcher.stop)
                moving, fire_queue, firing_until = None, 0, 0.0
                status = "Stopped"
            elif key in (ord("m"), ord("M")):
                latch = not latch
            elif key in (ord("t"), ord("T")):
                flip_tilt = not flip_tilt
                set_flips()
            elif key in (ord("p"), ord("P")):
                flip_pan = not flip_pan
                set_flips()
            elif key in (ord("r"), ord("R")):
                missiles = args.missiles
                status = "Reloaded"

            # hold mode: stop once the key stops repeating
            if moving and not latch and now > deadline:
                safe(launcher.stop)
                moving = None
                status = "Ready"

            # end of a fire cycle
            if firing_until and now >= firing_until:
                firing_until = 0.0
                safe(launcher.stop)
                status = "Ready"
                if fire_queue > 0:
                    fire_queue -= 1
                    time.sleep(0.3)
                    start_fire()

            if key != -1 or now - last_draw > 0.1:
                draw()
                last_draw = now
            if key == -1:
                time.sleep(0.01)

    try:
        curses.wrapper(main)
    finally:
        try:
            launcher.stop()
        except Exception:
            pass


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------


def calibrate(launcher, args, max_time=10.0):
    """Run the fire motor while the user presses Enter as each dart flies,
    then save how long one shot takes."""
    import select
    n = args.missiles
    print("Load %d darts and point the launcher somewhere safe." % n)
    input("Press Enter to start the fire motor... ")
    print("Firing. Press Enter the moment EACH dart flies out (Ctrl+C to abort).")
    shots = []
    launcher.fire()
    t0 = time.time()
    try:
        while len(shots) < n and time.time() - t0 < max_time:
            r, _, _ = select.select([sys.stdin], [], [], 0.05)
            if r:
                sys.stdin.readline()
                shots.append(time.time() - t0)
                print("  dart %d at %.2fs" % (len(shots), shots[-1]))
    finally:
        launcher.stop()
    if not shots:
        print("No darts recorded - nothing saved. Is the fire mechanism free?")
        return
    gaps = [b - a for a, b in zip(shots, shots[1:])]
    # Stopping right after a dart leaves the next one a full cycle away, so a
    # cycle is the gap between darts; with only one dart use its own time.
    # A little extra covers reaction time and is safe: the next dart is a
    # whole cycle later.
    cycle = sorted(gaps)[len(gaps) // 2] if gaps else shots[0]
    fire_time = round(cycle + 0.3, 2)
    print("Shots at %s" % ", ".join("%.2fs" % x for x in shots))
    save_settings(fire_time=fire_time)
    print("Saved fire time %.2fs to %s (used by the panel and the fire command)."
          % (fire_time, os.path.basename(SETTINGS_FILE)))
    if gaps and shots[0] > cycle + 0.5:
        print("Note: the first dart took longer (%.2fs), so the very first press "
              "after this may stop just short; press Fire again if so." % shots[0])


def hexint(s):
    return int(s, 0)


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="Control an old USB foam missile launcher.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__.split("Usage:")[1])
    ap.add_argument("command", nargs="?", default="ui",
                    help="ui (default), list, up, down, left, right, fire, stop, calibrate")
    ap.add_argument("value", nargs="?", type=int,
                    help="milliseconds to move, or number of missiles to fire")
    ap.add_argument("--flip-tilt", action="store_true")
    ap.add_argument("--flip-pan", action="store_true")
    ap.add_argument("--fire-time", type=float, default=default_fire_time())
    ap.add_argument("--missiles", type=int)
    ap.add_argument("--hold-delay", type=float, default=0.6,
                    help="seconds a single tap moves for (covers key-repeat delay)")
    ap.add_argument("--repeat-gap", type=float, default=0.2)
    ap.add_argument("--model", choices=sorted(BY_NAME))
    ap.add_argument("--vid", type=hexint)
    ap.add_argument("--pid", type=hexint)
    ap.add_argument("--backend", choices=["auto", "libusb", "hid"], default="auto")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)
    cmd = args.command.lower()

    if cmd == "list":
        devs = list_usb_devices()
        if not devs:
            print("No USB devices visible. Is pyusb/libusb-package or hidapi installed?")
            return 1
        for vid, pid, desc in devs:
            tag = "   <-- %s" % KNOWN[(vid, pid)].title if (vid, pid) in KNOWN else ""
            print("%04x:%04x  %s%s" % (vid, pid, desc, tag))
        return 0

    found = find_launcher(args)
    if not found:
        print("No known missile launcher found.\n"
              "Run:  python3 launcher.py list   and look for your launcher's ID.\n"
              "If it's there but not recognised, try e.g.\n"
              "  python3 launcher.py --model dreamlink --vid 0xVVVV --pid 0xPPPP")
        return 1
    vid, pid, cls = found
    proto = cls()
    if args.missiles is None:
        args.missiles = proto.missiles

    try:
        transport = open_transport(vid, pid, proto, args)
    except TransportError as e:
        print("Found %s (%04x:%04x) but %s" % (proto.title, vid, pid, e))
        return 2
    launcher = Launcher(proto, transport, args.flip_tilt, args.flip_pan)

    try:
        if cmd == "ui":
            run_ui(launcher, args, proto.title)
        elif cmd in (UP, DOWN, LEFT, RIGHT):
            launcher.move(cmd)
            time.sleep((args.value or 300) / 1000.0)
            launcher.stop()
        elif cmd == "fire":
            for i in range(args.value or 1):
                launcher.fire()
                time.sleep(args.fire_time)
                launcher.stop()
                time.sleep(0.3)
        elif cmd == "calibrate":
            calibrate(launcher, args)
        elif cmd == "stop":
            launcher.stop()
        else:
            print("Unknown command: %s" % cmd)
            return 1
    except KeyboardInterrupt:
        pass
    except TransportError as e:
        print(e)
        return 2
    finally:
        launcher.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
