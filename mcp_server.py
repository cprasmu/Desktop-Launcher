#!/usr/bin/env python3
"""
MCP server: lets Claude (Claude Code, Claude Desktop, any MCP client) drive
the USB missile launcher.

  .venv/bin/python mcp_server.py             talk to the real launcher
  .venv/bin/python mcp_server.py --dry-run   no launcher needed
  (also --flip-tilt, --flip-pan, --fire-time, --missiles, --model, --vid,
   --pid, --backend, --port, --camera; same meaning as for gui.py)

It speaks MCP over stdio, so the client starts it; you don't run it by hand.

macOS lets only one program open the launcher at a time, so:
  * if the control panel (gui.py) is running, every command is sent to the
    panel's local HTTP API, and you can watch it happen in the panel;
  * otherwise this server opens the launcher itself, and lets go of it after
    a few idle seconds so the panel can be started at any time.

Every tool waits until the motion or shot has finished before returning, so
Claude always sees the settled state.
"""

import argparse
import json
import sys
import threading
import time
import urllib.error
import urllib.request

import launcher as L

try:
    from mcp.server.mcpserver import Image, MCPServer
    from mcp.server.mcpserver.exceptions import ToolError
except ImportError:  # mcp < 2
    from mcp.server.fastmcp import FastMCP as MCPServer, Image
    from mcp.server.fastmcp.exceptions import ToolError

DIRECTIONS = (L.UP, L.DOWN, L.LEFT, L.RIGHT)
IDLE_RELEASE = 8.0  # seconds idle before the server lets go of the USB device


def log(*a):
    # stdout carries the MCP protocol: anything else must go to stderr
    print("[launcher-mcp]", *a, file=sys.stderr, flush=True)


# --------------------------------------------------------------------------
# Backends: the running panel, or our own Controller
# --------------------------------------------------------------------------


class PanelBackend:
    """Sends commands to a running gui.py through its /api endpoints."""
    kind = "panel"

    def __init__(self, base):
        self.base = base

    @staticmethod
    def find(first_port):
        for port in range(first_port, first_port + 20):
            base = "http://127.0.0.1:%d" % port
            try:
                with urllib.request.urlopen(base + "/api/state", timeout=0.3) as r:
                    s = json.load(r)
                if isinstance(s, dict) and "missiles" in s and "connected" in s:
                    return PanelBackend(base)
            except (OSError, ValueError):
                continue
        return None

    def _req(self, path, data=None):
        body = None if data is None else json.dumps(data).encode()
        req = urllib.request.Request(self.base + path, data=body,
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return json.load(r)
        except (OSError, ValueError) as e:
            raise ToolError("lost the control panel at %s (%s); try again" % (self.base, e))

    def state(self):
        return self._req("/api/state")

    def devices(self):
        return self._req("/api/devices")

    def move_for(self, d, secs):
        self._req("/api/move_for", {"dir": d, "secs": secs})

    def aim(self, steps, fire):
        self._req("/api/aim", {"steps": steps, "fire": fire})

    def fire(self, all_):
        self._req("/api/fire", {"all": all_})

    def stop(self):
        self._req("/api/stop", {"all": True})

    def reload(self):
        self._req("/api/reload", {})

    def flip(self, axis):
        self._req("/api/flip", {"axis": axis})

    def reconnect(self):
        self._req("/api/reconnect", {})


class LocalBackend:
    """Owns the launcher directly, through the panel's Controller class."""
    kind = "direct"

    def __init__(self, args):
        import gui  # the Controller lives there; importing it starts nothing
        self.ctl = gui.Controller(args)
        self.last_used = time.time()
        threading.Thread(target=self._idle_release, daemon=True).start()

    def _ensure(self):
        self.last_used = time.time()
        if self.ctl.launcher is None:
            self.ctl.connect()

    def _idle_release(self):
        while True:
            time.sleep(1.0)
            c = self.ctl
            with c.lock:
                busy = c.moving or c.firing() or c.aim_queue or c.fire_queue
                if c.launcher and not busy and time.time() - self.last_used > IDLE_RELEASE:
                    try:
                        c.launcher.close()
                    except Exception:
                        pass
                    c.launcher = None

    def state(self):
        s = self.ctl.state()
        if not s["connected"] and not s["error"] and self.ctl.title:
            s["error"] = None
            s["note"] = "idle: USB device released, reopened on the next command"
        return s

    def devices(self):
        return self.ctl.devices()

    def move_for(self, d, secs):
        self._ensure()
        self.ctl.move_for(d, secs)

    def aim(self, steps, fire):
        self._ensure()
        self.ctl.aim([tuple(s) for s in steps], fire=fire)

    def fire(self, all_):
        self._ensure()
        self.ctl.fire(all_=all_)

    def stop(self):
        self.last_used = time.time()
        self.ctl.stop(cancel_fire=True)

    def reload(self):
        self.ctl.reload()

    def flip(self, axis):
        self.ctl.flip(axis)

    def reconnect(self):
        self.last_used = time.time()
        self.ctl.connect()


class Hub:
    """Picks the panel when it is running, else drives the launcher itself."""

    def __init__(self, args):
        self.args = args
        self.local = None
        self.lock = threading.Lock()

    def get(self):
        with self.lock:
            panel = PanelBackend.find(self.args.port)
            if panel:
                if self.local and self.local.ctl.launcher:
                    # hand the device over to the panel
                    self.local.ctl.stop(cancel_fire=True)
                    self.local.ctl.launcher.close()
                    self.local.ctl.launcher = None
                return panel
            if self.local is None:
                self.local = LocalBackend(self.args)
            return self.local


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------


def busy(s):
    return bool(s.get("moving") or s.get("aiming") or s.get("firing"))


def wait_idle(be, timeout):
    """Poll until nothing is moving or firing. Returns the final state."""
    end = time.time() + timeout
    time.sleep(0.05)
    s = be.state()
    while busy(s) and time.time() < end:
        time.sleep(0.05)
        s = be.state()
    if busy(s):
        be.stop()
        s = be.state()
        s["warning"] = "timed out after %.0fs; stopped" % timeout
    return s


def summary(be, s, extra=None):
    out = {
        "via": "control panel (%s)" % be.base if be.kind == "panel" else "direct USB",
        "connected": s.get("connected"),
        "model": s.get("model"),
        "darts_left": s.get("missiles"),
        "capacity": s.get("capacity"),
        "moving": s.get("moving"),
        "firing": s.get("firing"),
        "fire_time_s": s.get("fireTime"),
        "flip_tilt": s.get("flipTilt"),
        "flip_pan": s.get("flipPan"),
    }
    for k in ("error", "note", "warning"):
        if s.get(k):
            out[k] = s[k]
    if extra:
        out.update(extra)
    return out


def check_ready(s):
    if not s.get("connected") and s.get("error"):
        raise ToolError(s["error"])


# --------------------------------------------------------------------------
# Tools
# --------------------------------------------------------------------------

INSTRUCTIONS = """\
Controls a USB foam-dart launcher on a turret (pan left/right, tilt up/down).
Moves are timed: the motor runs for the given seconds and then stops. Full
pan travel is roughly 6-8 s end to end, tilt roughly 1-1.5 s; it simply stalls
at the ends. Each shot runs the fire motor for the calibrated fire time
(a few seconds) and uses one dart. The launcher cannot sense darts, so the
count is tracked in software: call reload after the user reloads.
If the user has a webcam on the launcher, camera_snapshot shows what it
points at. Foam darts only: never aim or fire at people's faces or animals,
and confirm with the user before firing if anyone might be in the way."""


def build_server(hub, args):
    mcp = MCPServer("missile-launcher", instructions=INSTRUCTIONS)

    @mcp.tool()
    def launcher_status() -> dict:
        """Report whether the launcher is connected, how it is reached, darts
        left, and whether it is moving or firing."""
        be = hub.get()
        if be.kind == "direct":
            be._ensure()
        return summary(be, be.state())

    @mcp.tool()
    def move(direction: str, seconds: float = 0.5) -> dict:
        """Turn the turret in one direction for a number of seconds, then stop.

        direction: up, down, left or right.
        seconds: 0.05 to 10. About 0.2 s is a small nudge; a full sweep from
        one side to the other is roughly 6-8 s (pan) or 1-1.5 s (tilt).
        Returns once the move has finished."""
        direction = direction.strip().lower()
        if direction not in DIRECTIONS:
            raise ToolError("direction must be one of up, down, left, right")
        seconds = min(10.0, max(0.05, float(seconds)))
        be = hub.get()
        if be.kind == "panel" and seconds < 0.1:
            be.aim([[direction, seconds]], False)  # panel's move_for floors at 0.1 s
        else:
            be.move_for(direction, seconds)
        s = wait_idle(be, seconds + 3)
        check_ready(s)
        return summary(be, s, {"moved": direction, "seconds": seconds})

    @mcp.tool()
    def aim(steps: list[dict], fire: bool = False) -> dict:
        """Do up to 4 timed moves one after another (for example a pan then a
        tilt), and optionally fire one dart at the end.

        steps: e.g. [{"direction": "left", "seconds": 1.2},
                     {"direction": "up", "seconds": 0.3}]
        Each step lasts 0.03 to 5 seconds."""
        clean = []
        for st in steps[:4]:
            d = str(st.get("direction", "")).strip().lower()
            if d not in DIRECTIONS:
                raise ToolError("bad direction %r in steps" % d)
            clean.append([d, min(5.0, max(0.03, float(st.get("seconds", 0))))])
        if not clean and not fire:
            raise ToolError("give at least one step, or fire=true")
        be = hub.get()
        before = be.state().get("missiles")
        be.aim(clean, bool(fire))
        total = sum(x[1] for x in clean) + 0.2 * len(clean)
        s = wait_idle(be, total + (be.state().get("fireTime") or 5) + 5)
        check_ready(s)
        extra = {"steps_done": clean}
        if fire:
            extra["fired"] = max(0, (before or 0) - (s.get("missiles") or 0))
        return summary(be, s, extra)

    @mcp.tool()
    def fire(count: int = 1) -> dict:
        """Fire darts, one after another. count: how many (1 to the number left).
        Use count=0 to fire every dart left. Returns after the last shot.
        Only fire when the user has asked for it and nobody is in the line of fire."""
        be = hub.get()
        if be.kind == "direct":
            be._ensure()
        s = be.state()
        check_ready(s)
        left = s.get("missiles") or 0
        if left <= 0:
            raise ToolError("No darts left. Reload the launcher, then call reload.")
        n = left if count <= 0 else min(int(count), left)
        ft = s.get("fireTime") or 5
        fired = 0
        for i in range(n):
            if i:
                time.sleep(0.3)
            be.fire(False)
            s = wait_idle(be, ft + 5)
            if s.get("warning") or not s.get("connected"):
                break
            fired += 1
        check_ready(s)
        return summary(be, s, {"fired": fired})

    @mcp.tool()
    def stop() -> dict:
        """Stop all movement and firing immediately."""
        be = hub.get()
        be.stop()
        return summary(be, be.state())

    @mcp.tool()
    def reload(count: int = 0) -> dict:
        """Tell the software the launcher has been reloaded. The darts must be
        loaded by hand first. count is ignored unless smaller than capacity
        (the panel always resets to full)."""
        be = hub.get()
        be.reload()
        if be.kind == "direct" and 0 < count < be.ctl.capacity:
            be.ctl.missiles = count
        return summary(be, be.state())

    @mcp.tool()
    def flip_direction(axis: str) -> dict:
        """Swap a reversed axis: 'tilt' swaps up/down, 'pan' swaps left/right.
        Use it if a move goes the opposite way to the one asked for."""
        axis = axis.strip().lower()
        if axis not in ("tilt", "pan"):
            raise ToolError("axis must be 'tilt' or 'pan'")
        be = hub.get()
        be.flip(axis)
        return summary(be, be.state())

    @mcp.tool()
    def reconnect() -> dict:
        """Look for the launcher again (after plugging it in, or a USB error)."""
        be = hub.get()
        be.reconnect()
        return summary(be, be.state())

    @mcp.tool()
    def list_usb_devices() -> list[dict]:
        """List USB devices, marking any known launcher. Useful when the
        launcher is not found."""
        return hub.get().devices()

    @mcp.tool()
    def camera_snapshot(camera: int = -1):
        """Take one picture with the webcam on the launcher, to see where it
        points. camera: device index (default: --camera option, else 0).
        Needs opencv (pip install opencv-python-headless) and camera access
        for the app that runs Claude."""
        try:
            import cv2
        except ImportError:
            raise ToolError("Camera support isn't installed. Run: "
                               ".venv/bin/pip install opencv-python-headless")
        idx = args.camera if camera < 0 else camera
        cap = cv2.VideoCapture(idx)
        try:
            if not cap.isOpened():
                raise ToolError("Couldn't open camera %d (wrong index, or no "
                                   "camera permission in System Settings)" % idx)
            frame = None
            t0 = time.time()
            while time.time() - t0 < 3:  # let auto-exposure settle
                ok, f = cap.read()
                if ok:
                    frame = f
                    if time.time() - t0 > 0.8:
                        break
            if frame is None:
                raise ToolError("Camera %d returned no picture" % idx)
        finally:
            cap.release()
        h, w = frame.shape[:2]
        if w > 1024:
            frame = cv2.resize(frame, (1024, int(h * 1024 / w)))
        ok, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 80])
        return Image(data=buf.tobytes(), format="jpeg")

    return mcp


def main(argv=None):
    ap = argparse.ArgumentParser(description="MCP server for the USB missile launcher")
    ap.add_argument("--flip-tilt", action="store_true")
    ap.add_argument("--flip-pan", action="store_true")
    ap.add_argument("--fire-time", type=float, default=L.default_fire_time())
    ap.add_argument("--missiles", type=int)
    ap.add_argument("--model", choices=sorted(L.BY_NAME))
    ap.add_argument("--vid", type=L.hexint)
    ap.add_argument("--pid", type=L.hexint)
    ap.add_argument("--backend", choices=["auto", "libusb", "hid"], default="auto")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--port", type=int, default=8765, help="first port to look for the panel on")
    ap.add_argument("--camera", type=int, default=0, help="webcam index for camera_snapshot")
    args = ap.parse_args(argv)

    # stdout carries MCP; launcher.py's prints (e.g. dry-run packets) go to stderr
    L.print = lambda *a, **k: log(*a)
    build_server(Hub(args), args).run("stdio")


if __name__ == "__main__":
    main()
