#!/usr/bin/env python3
"""
Graphical control panel for the USB missile launcher.

Starts a small local web server (only reachable from this Mac) and opens the
control panel in your browser. Uses launcher.py for the USB side.

  python3 gui.py                 normal
  python3 gui.py --flip-tilt     same options as launcher.py
  python3 gui.py --dry-run       try the panel without a launcher plugged in
  python3 gui.py --port 8765 --no-browser

The panel has a d-pad, timed "long" turns, fire/fire-all, and a live view
from a webcam mounted on the launcher. Clicking the picture aims there; with
"Camera feedback" on, the page (JavaScript in PAGE below) tracks the clicked
spot between moves and corrects until it is under the crosshair.

Server side, the Controller owns the launcher. Every motor action goes
through it under one lock, and a background loop (_loop) ends holds, timed
moves, click-to-aim steps and fire cycles. The page talks to it via small
JSON POSTs to /api/* and polls /api/state.

Browser-only settings (crosshair, Pan/Tilt speeds, camera choice) are kept
in the browser's localStorage; the fire time is in settings.json.
"""

import argparse
import json
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import launcher as L

HOLD_TIMEOUT = 0.45  # stop if the page stops saying "still holding" (tab closed etc.)


class Controller:
    def __init__(self, args):
        self.args = args
        self.lock = threading.RLock()
        self.launcher = None
        self.title = None
        self.ids = None
        self.error = None
        self.moving = None
        self.move_until = 0.0  # timed move: stop at this time
        self.aim_queue = []    # [(dir, secs)] still to do for a click-to-aim
        self.aim_fire = False  # fire once the aim queue is done
        self.last_hold = 0.0
        self.firing_until = 0.0
        self.fire_queue = 0
        self.missiles = 0
        self.capacity = 0
        self.flip_tilt = args.flip_tilt
        self.flip_pan = args.flip_pan
        self.connect()
        threading.Thread(target=self._loop, daemon=True).start()

    # ---- connection -----------------------------------------------------
    def connect(self):
        with self.lock:
            if self.launcher:
                try:
                    self.launcher.close()
                except Exception:
                    pass
                self.launcher = None
            found = L.find_launcher(self.args)
            if not found:
                self.error = "No launcher found. Check the cable, then press Reconnect."
                return
            vid, pid, cls = found
            proto = cls()
            try:
                t = L.open_transport(vid, pid, proto, self.args)
            except L.TransportError as e:
                self.error = "Found %s but couldn't talk to it: %s" % (proto.title, e)
                return
            self.launcher = L.Launcher(proto, t, self.flip_tilt, self.flip_pan)
            self.title = proto.title
            self.ids = "%04x:%04x" % (vid, pid)
            self.capacity = self.args.missiles or proto.missiles
            if self.missiles == 0 or self.missiles > self.capacity:
                self.missiles = self.capacity
            self.error = None

    def _call(self, fn, *a):
        try:
            fn(*a)
            return True
        except L.TransportError as e:
            self.error = "USB error: %s (unplugged?)" % e
            # release the device so Reconnect (or another program) can open it
            try:
                self.launcher.t.close()
            except Exception:
                pass
            self.launcher = None
            return False

    # ---- actions --------------------------------------------------------
    def move(self, d):
        with self.lock:
            if not self.launcher or self.firing():
                return
            self.last_hold = time.time()
            self.move_until = 0.0
            self.aim_queue, self.aim_fire = [], False
            if d != self.moving and self._call(self.launcher.move, d):
                self.moving = d

    def move_for(self, d, secs):
        """Move in one direction for a fixed time, then stop by itself."""
        with self.lock:
            if not self.launcher or self.firing():
                return
            if d != self.moving and not self._call(self.launcher.move, d):
                return
            self.moving = d
            self.move_until = time.time() + secs

    def aim(self, steps, fire=False):
        """Click-to-aim: a list of (dir, seconds) timed moves done one after
        another, optionally followed by one shot."""
        with self.lock:
            if not self.launcher or self.firing():
                return
            if self.moving:
                self._call(self.launcher.stop)
                self.moving = None
            self.aim_queue = [(d, s) for d, s in steps if s >= 0.03]
            self.aim_fire = fire
            self._next_aim()

    def _next_aim(self):
        if self.aim_queue:
            d, secs = self.aim_queue.pop(0)
            self.move_for(d, secs)
        elif self.aim_fire:
            self.aim_fire = False
            self.fire()

    def stop(self, cancel_fire=False):
        with self.lock:
            self.moving = None
            self.move_until = 0.0
            self.aim_queue, self.aim_fire = [], False
            if cancel_fire:
                self.fire_queue = 0
                self.firing_until = 0.0
            if self.launcher:
                self._call(self.launcher.stop)

    def firing(self):
        return time.time() < self.firing_until

    def fire(self, all_=False):
        with self.lock:
            if not self.launcher or self.firing() or self.missiles <= 0:
                return
            self.fire_queue = self.missiles - 1 if all_ else 0
            self._fire_one()

    def _fire_one(self):
        if self.moving:
            self._call(self.launcher.stop)
            self.moving = None
        if self._call(self.launcher.fire):
            self.missiles -= 1
            self.firing_until = time.time() + self.args.fire_time

    def reload(self):
        with self.lock:
            self.missiles = self.capacity

    def flip(self, axis):
        with self.lock:
            if axis == "tilt":
                self.flip_tilt = not self.flip_tilt
            else:
                self.flip_pan = not self.flip_pan
            if self.launcher:
                self.launcher.swap = {}
                if self.flip_tilt:
                    self.launcher.swap.update({L.UP: L.DOWN, L.DOWN: L.UP})
                if self.flip_pan:
                    self.launcher.swap.update({L.LEFT: L.RIGHT, L.RIGHT: L.LEFT})

    def _loop(self):
        while True:
            time.sleep(0.01)  # fine timing for short click-to-aim moves
            with self.lock:
                now = time.time()
                if self.moving and self.move_until:
                    if now >= self.move_until:
                        queue, fire = self.aim_queue, self.aim_fire
                        self.stop()
                        if queue or fire:
                            self.aim_queue, self.aim_fire = queue, fire
                            time.sleep(0.08)  # let the motor settle between axes
                            self._next_aim()
                elif self.moving and not self.latch_ok() and now - self.last_hold > HOLD_TIMEOUT:
                    self.stop()
                if self.firing_until and now >= self.firing_until:
                    self.firing_until = 0.0
                    if self.launcher:
                        self._call(self.launcher.stop)
                    if self.fire_queue > 0 and self.launcher and self.missiles > 0:
                        self.fire_queue -= 1
                        time.sleep(0.3)
                        self._fire_one()

    latch = False

    def latch_ok(self):
        return self.latch

    def state(self):
        with self.lock:
            left = max(0.0, self.firing_until - time.time())
            return {
                "connected": self.launcher is not None,
                "model": self.title, "ids": self.ids,
                "kind": self.launcher.t.kind if self.launcher else None,
                "error": self.error,
                "moving": self.moving, "timed": self.move_until > 0,
                "aiming": bool(self.aim_queue) or (self.move_until > 0 and self.aim_fire),
                "firing": left > 0, "fireLeft": left, "fireTime": self.args.fire_time,
                "missiles": self.missiles, "capacity": self.capacity,
                "flipTilt": self.flip_tilt, "flipPan": self.flip_pan,
                "latch": self.latch,
            }

    def devices(self):
        return [{"id": "%04x:%04x" % (v, p), "name": n,
                 "known": L.KNOWN[(v, p)].title if (v, p) in L.KNOWN else None}
                for v, p, n in L.list_usb_devices()]


def make_handler(ctl, server_ref):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _json(self, obj, code=200):
            body = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path == "/":
                body = PAGE.encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif self.path == "/api/state":
                self._json(ctl.state())
            elif self.path == "/api/devices":
                self._json(ctl.devices())
            else:
                self.send_error(404)

        def do_POST(self):
            # Only accept requests from our own page
            origin = self.headers.get("Origin")
            host = self.headers.get("Host", "")
            if origin and origin.split("//", 1)[-1] != host:
                return self.send_error(403)
            n = int(self.headers.get("Content-Length") or 0)
            try:
                data = json.loads(self.rfile.read(n) or b"{}")
            except ValueError:
                data = {}
            p = self.path
            if p == "/api/move" and data.get("dir") in (L.UP, L.DOWN, L.LEFT, L.RIGHT):
                ctl.move(data["dir"])
            elif p == "/api/move_for" and data.get("dir") in (L.UP, L.DOWN, L.LEFT, L.RIGHT):
                try:
                    secs = min(10.0, max(0.1, float(data.get("secs", 1.5))))
                except (TypeError, ValueError):
                    secs = 1.5
                ctl.move_for(data["dir"], secs)
            elif p == "/api/aim":
                steps = []
                for st in (data.get("steps") or [])[:4]:
                    try:
                        d, secs = st[0], float(st[1])
                    except (TypeError, ValueError, IndexError):
                        continue
                    if d in (L.UP, L.DOWN, L.LEFT, L.RIGHT):
                        steps.append((d, min(5.0, max(0.0, secs))))
                ctl.aim(steps, fire=bool(data.get("fire")))
            elif p == "/api/stop":
                ctl.stop(cancel_fire=bool(data.get("all")))
            elif p == "/api/fire":
                ctl.fire(all_=bool(data.get("all")))
            elif p == "/api/reload":
                ctl.reload()
            elif p == "/api/flip" and data.get("axis") in ("tilt", "pan"):
                ctl.flip(data["axis"])
            elif p == "/api/latch":
                ctl.latch = bool(data.get("on"))
                if not ctl.latch:
                    ctl.stop()
            elif p == "/api/reconnect":
                ctl.connect()
            elif p == "/api/quit":
                self._json(ctl.state())
                ctl.stop(cancel_fire=True)
                threading.Thread(target=server_ref[0].shutdown, daemon=True).start()
                return
            else:
                return self.send_error(404)
            self._json(ctl.state())

    return H


PAGE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Missile Command</title>
<style>
  :root {
    --bg: #14171a; --panel: #1d2125; --edge: #2c3237; --text: #e6e8ea;
    --dim: #8a939b; --green: #5fd38d; --amber: #f2b33d; --red: #e5484d; --red-d: #a8282c;
  }
  * { box-sizing: border-box; }
  html, body { margin: 0; height: 100%; }
  body {
    background: radial-gradient(ellipse at top, #1c2126, var(--bg) 70%);
    color: var(--text); font: 15px/1.4 -apple-system, BlinkMacSystemFont, "SF Pro Text", sans-serif;
    display: flex; align-items: center; justify-content: center;
    user-select: none; -webkit-user-select: none;
  }
  .console {
    width: min(1040px, 96vw); background: var(--panel); border: 1px solid var(--edge);
    border-radius: 18px; padding: 22px 26px 18px; box-shadow: 0 20px 60px rgba(0,0,0,.45);
  }
  header { display: flex; align-items: baseline; justify-content: space-between; gap: 12px; }
  h1 { font-size: 13px; letter-spacing: .22em; text-transform: uppercase; margin: 0; color: var(--dim); font-weight: 600; }
  .conn { display: flex; align-items: center; gap: 8px; font-size: 13px; color: var(--dim); }
  .dot { width: 9px; height: 9px; border-radius: 50%; background: var(--red); box-shadow: 0 0 8px var(--red); }
  .dot.on { background: var(--green); box-shadow: 0 0 8px var(--green); }
  .model { font-size: 22px; font-weight: 600; margin: 4px 0 18px; }

  .grid { display: grid; grid-template-columns: 1fr 1fr; gap: 26px; align-items: center; }
  @media (max-width: 640px) { .grid { grid-template-columns: 1fr; } }

  /* D-pad */
  .pad { position: relative; width: 240px; height: 240px; margin: 0 auto; }
  .pad .ring { position: absolute; inset: 0; border-radius: 50%; background: #171a1d; border: 1px solid var(--edge); }
  .dir {
    position: absolute; width: 78px; height: 78px; border-radius: 16px; border: 1px solid #3a4148;
    background: linear-gradient(#2a3036, #22272c); color: var(--text); cursor: pointer;
    display: flex; align-items: center; justify-content: center; touch-action: none;
    transition: background .08s, transform .08s, box-shadow .08s;
  }
  .dir svg { width: 30px; height: 30px; fill: currentColor; }
  .dir:hover { border-color: #4b545c; }
  .dir.active { background: linear-gradient(#3b6b4f, #2e5640); border-color: var(--green); transform: scale(.96);
                box-shadow: 0 0 18px rgba(95,211,141,.35); }
  .up { left: 81px; top: 4px; } .down { left: 81px; bottom: 4px; }
  .left { left: 4px; top: 81px; } .right { right: 4px; top: 81px; }
  .hub { position: absolute; left: 92px; top: 92px; width: 56px; height: 56px; border-radius: 50%;
         background: #22272c; border: 1px solid #3a4148; color: var(--dim); font-size: 11px; font-weight: 700;
         letter-spacing: .08em; cursor: pointer; }
  .hub:hover { color: var(--text); }

  /* Fire */
  .firezone { display: flex; flex-direction: column; align-items: center; gap: 16px; }
  .fire {
    position: relative; width: 170px; height: 170px; border-radius: 50%; border: 6px solid #3a2224;
    background: radial-gradient(circle at 38% 32%, #ff7a7e, var(--red) 45%, var(--red-d));
    color: #fff; font-size: 24px; font-weight: 800; letter-spacing: .12em; cursor: pointer;
    box-shadow: 0 8px 0 #6d1a1d, 0 12px 30px rgba(229,72,77,.35);
    transition: transform .06s, box-shadow .06s, filter .2s;
  }
  .fire:active:not(:disabled) { transform: translateY(6px); box-shadow: 0 2px 0 #6d1a1d, 0 6px 16px rgba(229,72,77,.3); }
  .fire:disabled { filter: grayscale(.85) brightness(.6); cursor: not-allowed; }
  .fire .prog { position: absolute; inset: -12px; pointer-events: none; }
  .fire .prog circle { fill: none; stroke: var(--amber); stroke-width: 5; stroke-linecap: round;
                        transform: rotate(-90deg); transform-origin: 50% 50%; }
  .ammo { display: flex; gap: 10px; }
  .shell { width: 18px; height: 46px; border-radius: 9px 9px 3px 3px; border: 1px solid #4a3a2a;
           background: linear-gradient(90deg, #f6c35a, var(--amber) 55%, #b77d18); transition: opacity .3s, filter .3s; }
  .shell.spent { background: #262b30; border-color: #3a4148; }
  .long { display: flex; gap: 8px; justify-content: center; align-items: center; margin-top: 14px; }
  .long select { background: #262b30; color: var(--text); border: 1px solid #3a4148; border-radius: 9px;
                 padding: 7px 8px; font: inherit; font-size: 13px; }
  button.small.going { border-color: var(--green); color: var(--green); }
  /* Camera */
  .cam { position: relative; width: 100%; aspect-ratio: 16 / 9; max-height: 62vh; margin: 0 auto 8px;
         background: #0d0f11; border: 1px solid var(--edge); border-radius: 12px; overflow: hidden; cursor: crosshair; }
  .cam video { position: absolute; inset: 0; width: 100%; height: 100%; object-fit: fill; display: block; }
  .cam svg { position: absolute; inset: 0; width: 100%; height: 100%; pointer-events: none; }
  .cam .xh line, .cam .xh circle { stroke: var(--red); stroke-width: 2; fill: none; vector-effect: non-scaling-stroke;
                                   filter: drop-shadow(0 0 2px rgba(0,0,0,.9)); }
  .cam .trk { stroke: var(--green); stroke-width: 2; fill: none; vector-effect: non-scaling-stroke; transition: opacity .4s; }
  .cam .trk.lost { stroke: var(--red); }
  .cam .tgt { stroke: var(--amber); stroke-width: 2; fill: none; vector-effect: non-scaling-stroke; transition: opacity .6s; }
  .cam .off { position: absolute; inset: 0; display: flex; flex-direction: column; gap: 10px; align-items: center;
              justify-content: center; color: var(--dim); font-size: 14px; text-align: center; padding: 20px; cursor: default; }
  .camctl { display: flex; gap: 10px 16px; flex-wrap: wrap; align-items: center; justify-content: space-between;
            font-size: 12px; color: var(--dim); margin-bottom: 18px; }
  .camctl label { display: flex; align-items: center; gap: 6px; }
  .camctl select { background: #262b30; color: var(--text); border: 1px solid #3a4148; border-radius: 8px;
                   padding: 5px 6px; font: inherit; max-width: 220px; }
  .camctl input[type=range] { width: 90px; accent-color: var(--green); }
  .camctl .val { color: var(--text); font: 11px ui-monospace, Menlo, monospace; min-width: 34px; }
  .row { display: flex; gap: 10px; flex-wrap: wrap; justify-content: center; }

  button.small {
    background: #262b30; color: var(--text); border: 1px solid #3a4148; border-radius: 9px;
    padding: 8px 13px; font: inherit; font-size: 13px; cursor: pointer;
  }
  button.small:hover:not(:disabled) { border-color: #59626b; }
  button.small:disabled { opacity: .4; cursor: not-allowed; }
  button.small.on { border-color: var(--green); color: var(--green); }
  button.small.danger { color: #ff8b8f; }

  .status { margin-top: 20px; padding: 11px 14px; border-radius: 10px; background: #171a1d;
            border: 1px solid var(--edge); font: 13px ui-monospace, "SF Mono", Menlo, monospace; color: var(--dim);
            display: flex; justify-content: space-between; gap: 12px; }
  .status b { color: var(--text); font-weight: 600; }
  .status.err { color: #ffb4b6; border-color: #5a2a2d; }
  .controls { margin-top: 14px; display: flex; justify-content: space-between; flex-wrap: wrap; gap: 10px; }
  .keys { margin-top: 14px; font-size: 12px; color: var(--dim); text-align: center; }
  kbd { font: 11px ui-monospace, Menlo, monospace; border: 1px solid #3a4148; border-bottom-width: 2px;
        border-radius: 5px; padding: 1px 5px; color: var(--text); background: #22272c; }
  .devices { margin-top: 12px; font: 12px ui-monospace, Menlo, monospace; color: var(--dim); display: none;
             max-height: 160px; overflow: auto; background: #171a1d; border-radius: 8px; padding: 8px 12px; }
  .devices .hit { color: var(--green); }
</style>
</head>
<body>
<div class="console">
  <header>
    <h1>Missile Command</h1>
    <div class="conn"><span class="dot" id="dot"></span><span id="conn">connecting…</span></div>
  </header>
  <div class="model" id="model">—</div>

  <div class="cam" id="cam">
    <video id="video" autoplay playsinline muted></video>
    <svg id="overlay" viewBox="0 0 1000 1000" preserveAspectRatio="none">
      <g class="xh" id="xh">
        <line id="xhH1"/><line id="xhH2"/><line id="xhV1"/><line id="xhV2"/>
      </g>
      <circle class="tgt" id="tgt" r="0" style="opacity:0"/>
      <rect class="trk" id="trk" width="0" height="0" style="opacity:0"/>
    </svg>
    <div class="off" id="camoff">
      <div id="camoffMsg">Camera is off.</div>
      <button class="small" id="camStart">Start camera</button>
    </div>
  </div>
  <div class="camctl">
    <div class="row" style="justify-content:flex-start">
      <select id="camSel" title="Camera"><option value="">Camera…</option></select>
      <label title="Seconds of turning needed to sweep one full picture width">Pan
        <input type="range" id="panGain" min="0.2" max="6" step="0.05"><span class="val" id="panVal"></span></label>
      <label title="Seconds of tilting needed to sweep one full picture height">Tilt
        <input type="range" id="tiltGain" min="0.1" max="4" step="0.05"><span class="val" id="tiltVal"></span></label>
      <label title="Watch the camera while aiming: move in steps until the clicked spot is under the crosshair, and tune Pan/Tilt as it goes">
        <input type="checkbox" id="track"> Camera feedback</label>
      <label><input type="checkbox" id="aimFire"> Fire when aimed</label>
    </div>
    <div class="row">
      <span>Click to aim · <kbd>Shift</kbd>+click = where darts hit</span>
      <button class="small" id="xhReset">Centre crosshair</button>
    </div>
  </div>

  <div class="grid">
    <div>
    <div class="pad">
      <div class="ring"></div>
      <button class="dir up" data-dir="up" aria-label="Up"><svg viewBox="0 0 24 24"><path d="M12 6l7 9H5z"/></svg></button>
      <button class="dir left" data-dir="left" aria-label="Left"><svg viewBox="0 0 24 24"><path d="M6 12l9-7v14z"/></svg></button>
      <button class="dir right" data-dir="right" aria-label="Right"><svg viewBox="0 0 24 24"><path d="M18 12l-9 7V5z"/></svg></button>
      <button class="dir down" data-dir="down" aria-label="Down"><svg viewBox="0 0 24 24"><path d="M12 18l-7-9h14z"/></svg></button>
      <button class="hub" id="stop" title="Stop (S)">STOP</button>
    </div>
    <div class="long">
      <button class="small" id="longLeft" title="Turn left for the chosen time (Shift+←)">&#9664;&#9664; Long left</button>
      <select id="longSecs" title="How long a long turn lasts">
        <option value="0.75">0.75 s</option><option value="1.5" selected>1.5 s</option>
        <option value="3">3 s</option><option value="5">5 s</option>
      </select>
      <button class="small" id="longRight" title="Turn right for the chosen time (Shift+→)">Long right &#9654;&#9654;</button>
    </div>
    </div>

    <div class="firezone">
      <button class="fire" id="fire" title="Fire (Space)">FIRE
        <svg class="prog" viewBox="0 0 194 194"><circle id="ring" cx="97" cy="97" r="92"/></svg>
      </button>
      <div class="ammo" id="ammo"></div>
      <div class="row">
        <button class="small" id="fireall">Fire all</button>
        <button class="small" id="reload">Reload</button>
      </div>
    </div>
  </div>

  <div class="status" id="status"><span id="msg">Ready</span><span id="ids"></span></div>

  <div class="controls">
    <div class="row">
      <button class="small" id="latch" title="Click a direction once to keep moving until Stop">Latch movement</button>
      <button class="small" id="flipTilt">Flip up/down</button>
      <button class="small" id="flipPan">Flip left/right</button>
    </div>
    <div class="row">
      <button class="small" id="reconnect">Reconnect</button>
      <button class="small" id="devbtn">USB devices</button>
      <button class="small danger" id="quit">Quit</button>
    </div>
  </div>
  <div class="devices" id="devices"></div>

  <div class="keys"><kbd>←</kbd> <kbd>↑</kbd> <kbd>→</kbd> <kbd>↓</kbd> aim (hold) &nbsp;·&nbsp;
    <kbd>Shift</kbd>+<kbd>←</kbd>/<kbd>→</kbd> long turn &nbsp;·&nbsp; <kbd>Space</kbd> fire &nbsp;·&nbsp; <kbd>S</kbd> stop &nbsp;·&nbsp; <kbd>R</kbd> reload</div>
</div>

<script>
const $ = id => document.getElementById(id);
let S = {}; let held = null; let heartbeat = null; let dead = false;
const CIRC = 2 * Math.PI * 92;
$("ring").style.strokeDasharray = CIRC;
$("ring").style.strokeDashoffset = CIRC;

async function api(path, body) {
  try {
    const r = await fetch(path, body === undefined ? {} :
      {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)});
    if (!r.ok) return;
    const j = await r.json();
    if (path.endsWith("devices")) return j;
    render(j);
    return j;
  } catch (e) {
    if (!dead) { $("conn").textContent = "panel closed"; $("dot").className = "dot";
      $("msg").textContent = "Lost contact with the controller. Re-run it from Terminal."; $("status").className = "status err"; }
  }
}

function render(s) {
  S = s;
  $("dot").className = "dot" + (s.connected ? " on" : "");
  $("conn").textContent = s.connected ? "connected via " + s.kind : "not connected";
  $("model").textContent = s.model || "No launcher";
  $("ids").textContent = s.ids || "";
  const ammo = $("ammo");
  if (ammo.children.length !== s.capacity) {
    ammo.innerHTML = ""; for (let i = 0; i < s.capacity; i++) ammo.appendChild(Object.assign(document.createElement("div"), {className: "shell"}));
  }
  [...ammo.children].forEach((el, i) => el.classList.toggle("spent", i >= s.missiles));
  const canFire = s.connected && !s.firing && s.missiles > 0;
  $("fire").disabled = !canFire; $("fireall").disabled = !canFire;
  $("ring").style.strokeDashoffset = s.firing ? CIRC * (s.fireLeft / s.fireTime) : CIRC;
  document.querySelectorAll(".dir").forEach(b => b.classList.toggle("active", s.moving === b.dataset.dir));
  $("longLeft").classList.toggle("going", !!s.timed && s.moving === "left");
  $("longRight").classList.toggle("going", !!s.timed && s.moving === "right");
  $("longLeft").disabled = $("longRight").disabled = !s.connected || s.firing;
  $("latch").classList.toggle("on", s.latch);
  $("flipTilt").classList.toggle("on", s.flipTilt);
  $("flipPan").classList.toggle("on", s.flipPan);
  let msg, err = false;
  if (s.error) { msg = s.error; err = true; }
  else if (s.firing) msg = "FIRING…";
  else if (aimMsg) msg = aimMsg;
  else if (s.aiming) msg = "Aiming… (" + s.moving + ")";
  else if (s.moving) msg = "Moving " + s.moving + (s.timed ? "  (timed)" : s.latch ? "  (press Stop)" : "");
  else if (s.missiles === 0) msg = "Out of missiles — load them and press Reload";
  else msg = "Ready";
  $("msg").textContent = msg;
  $("status").className = "status" + (err ? " err" : "");
}

function startMove(dir) {
  cancelAim();
  if (S.latch) { api("/api/move", {dir}); return; }
  if (held === dir) return;
  held = dir; api("/api/move", {dir});
  clearInterval(heartbeat);
  heartbeat = setInterval(() => api("/api/move", {dir}), 150);
}
function endMove(dir) {
  if (S.latch || held === null || (dir && held !== dir)) return;
  held = null; clearInterval(heartbeat); api("/api/stop", {});
}

document.querySelectorAll(".dir").forEach(b => {
  const d = b.dataset.dir;
  b.addEventListener("pointerdown", e => { b.setPointerCapture(e.pointerId); startMove(d); });
  b.addEventListener("pointerup", () => endMove(d));
  b.addEventListener("pointercancel", () => endMove(d));
  b.addEventListener("lostpointercapture", () => endMove(d));
});
$("stop").onclick = () => { cancelAim(); held = null; clearInterval(heartbeat); api("/api/stop", {all: true}); };
function longTurn(dir) {
  cancelAim();
  held = null; clearInterval(heartbeat);
  localStorage.setItem("longSecs", $("longSecs").value);
  api("/api/move_for", {dir, secs: parseFloat($("longSecs").value)});
}
if (localStorage.getItem("longSecs")) $("longSecs").value = localStorage.getItem("longSecs");
$("longLeft").onclick = () => longTurn("left");
$("longRight").onclick = () => longTurn("right");
$("fire").onclick = () => api("/api/fire", {});
$("fireall").onclick = () => api("/api/fire", {all: true});
$("reload").onclick = () => api("/api/reload", {});
$("latch").onclick = () => api("/api/latch", {on: !S.latch});
$("flipTilt").onclick = () => api("/api/flip", {axis: "tilt"});
$("flipPan").onclick = () => api("/api/flip", {axis: "pan"});
$("reconnect").onclick = () => { $("msg").textContent = "Looking for launcher…"; api("/api/reconnect", {}); };
$("quit").onclick = async () => { await api("/api/quit", {}); dead = true;
  document.body.innerHTML = '<div style="color:#8a939b;font-size:15px">Controller stopped. You can close this tab.</div>'; };
$("devbtn").onclick = async () => {
  const box = $("devices");
  if (box.style.display === "block") { box.style.display = "none"; return; }
  const list = await api("/api/devices") || [];
  box.innerHTML = list.length ? list.map(d => `<div class="${d.known ? "hit" : ""}">${d.id}  ${d.name || ""}${d.known ? "  ← " + d.known : ""}</div>`).join("")
                              : "No USB devices visible.";
  box.style.display = "block";
};

const KEYS = {ArrowUp: "up", ArrowDown: "down", ArrowLeft: "left", ArrowRight: "right",
              w: "up", a: "left", d: "right", z: "down"};
document.addEventListener("keydown", e => {
  const k = e.key.length === 1 ? e.key.toLowerCase() : e.key;
  if (e.shiftKey && (k === "ArrowLeft" || k === "ArrowRight")) { e.preventDefault(); if (!e.repeat) longTurn(KEYS[k]); }
  else if (KEYS[k]) { e.preventDefault(); if (!(e.repeat && S.latch)) startMove(KEYS[k]); }
  else if (k === " ") { e.preventDefault(); if (!e.repeat) api("/api/fire", {}); }
  else if (k === "s" || k === "Enter" || k === "Escape") { cancelAim(); held = null; clearInterval(heartbeat); api("/api/stop", {all: true}); }
  else if (k === "r") api("/api/reload", {});
});
document.addEventListener("keyup", e => {
  const k = e.key.length === 1 ? e.key.toLowerCase() : e.key;
  if (KEYS[k] && !(S.timed && held === null)) endMove(KEYS[k]);
});
window.addEventListener("blur", () => endMove());

/* ---------------- camera + click to aim ---------------- */
const video = $("video");
const store = {
  get(k, d) { const v = localStorage.getItem(k); return v === null ? d : JSON.parse(v); },
  set(k, v) { localStorage.setItem(k, JSON.stringify(v)); },
};
let xh = store.get("crosshair", {x: 0.5, y: 0.5});
let gains = store.get("gains", {pan: 1.2, tilt: 0.8});
let aimToken = 0;        // bumped to cancel a running camera-guided aim
let aimMsg = "";         // status line text while/after aiming
let aimMsgTimer = null;
function cancelAim() { aimToken++; }
function say(msg, keepMs) {
  aimMsg = msg; clearTimeout(aimMsgTimer);
  if (keepMs) aimMsgTimer = setTimeout(() => { aimMsg = ""; }, keepMs);
  if (S && S.connected !== undefined) render(S);
}

function drawCrosshair() {
  const X = xh.x * 1000, Y = xh.y * 1000, g = 14, len = 70;
  const set = (id, x1, y1, x2, y2) => { const l = $(id); l.setAttribute("x1", x1); l.setAttribute("y1", y1);
                                         l.setAttribute("x2", x2); l.setAttribute("y2", y2); };
  set("xhH1", X - len, Y, X - g, Y); set("xhH2", X + g, Y, X + len, Y);
  set("xhV1", X, Y - len * 1.2, X, Y - g); set("xhV2", X, Y + g, X, Y + len * 1.2);
}
function showGains() {
  $("panGain").value = gains.pan; $("tiltGain").value = gains.tilt;
  $("panVal").textContent = gains.pan.toFixed(2) + "s"; $("tiltVal").textContent = gains.tilt.toFixed(2) + "s";
}
$("panGain").oninput = () => { gains.pan = +$("panGain").value; store.set("gains", gains); showGains(); };
$("tiltGain").oninput = () => { gains.tilt = +$("tiltGain").value; store.set("gains", gains); showGains(); };
$("track").checked = store.get("track", true);
$("track").onchange = () => store.set("track", $("track").checked);
$("aimFire").checked = store.get("aimFire", false);
$("aimFire").onchange = () => store.set("aimFire", $("aimFire").checked);
$("xhReset").onclick = () => { xh = {x: 0.5, y: 0.5}; store.set("crosshair", xh); drawCrosshair(); };
drawCrosshair(); showGains();

function camError(msg) {
  $("camoff").style.display = "flex"; $("camoffMsg").textContent = msg;
}
async function startCamera(deviceId) {
  if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
    return camError("This browser can't use cameras here. Open the panel in Chrome or Safari.");
  }
  if (video.srcObject) video.srcObject.getTracks().forEach(t => t.stop());
  const want = deviceId || store.get("camId", null);
  const base = {width: {ideal: 1280}, height: {ideal: 720}};
  let stream;
  try {
    stream = await navigator.mediaDevices.getUserMedia(
      {video: want ? {...base, deviceId: {exact: want}} : base, audio: false});
  } catch (e) {
    if (want && e.name === "OverconstrainedError") { store.set("camId", null); return startCamera(); }
    return camError(e.name === "NotAllowedError"
      ? "Camera blocked. Allow camera access for this page (and for your browser in System Settings › Privacy & Security › Camera), then press Start."
      : "Couldn't start the camera: " + e.message);
  }
  // Prefer the launcher's Logitech camera if we got some other one
  const devs = (await navigator.mediaDevices.enumerateDevices()).filter(d => d.kind === "videoinput");
  const cur = stream.getVideoTracks()[0].getSettings().deviceId;
  const logi = devs.find(d => /046d:08b6|c920|logi/i.test(d.label));
  if (!deviceId && !want && logi && logi.deviceId !== cur) { stream.getTracks().forEach(t => t.stop()); return startCamera(logi.deviceId); }
  video.srcObject = stream;
  const sel = $("camSel");
  sel.innerHTML = devs.map(d => `<option value="${d.deviceId}">${d.label || "Camera"}</option>`).join("");
  sel.value = stream.getVideoTracks()[0].getSettings().deviceId || "";
  $("camoff").style.display = "none";
}
video.addEventListener("loadedmetadata", () => {
  if (video.videoWidth && video.videoHeight) $("cam").style.aspectRatio = video.videoWidth + " / " + video.videoHeight;
});
$("camSel").onchange = () => { store.set("camId", $("camSel").value); startCamera($("camSel").value); };
$("camStart").onclick = () => startCamera();

function flashTarget(fx, fy) {
  const t = $("tgt");
  t.setAttribute("cx", fx * 1000); t.setAttribute("cy", fy * 1000); t.setAttribute("r", 18);
  t.style.transition = "none"; t.style.opacity = 1;
  requestAnimationFrame(() => { t.style.transition = "opacity .9s"; t.style.opacity = 0; });
}

/* ---- camera-guided aiming ----
   The camera turns with the launcher, so turning right slides the whole
   picture left. We keep a small patch of the picture around the clicked
   spot, move in steps, find the patch again after each step (normalised
   cross-correlation on a small grey copy of the frame) and correct until it
   is under the crosshair. Each step also measures how far a second of motor
   time really moves the picture, which keeps Pan/Tilt tuned. */
const TRK = {
  W: 320,            // width of the grey copy we search in
  T: 31,             // target patch size (px in that copy, odd)
  GW: 112, GH: 72,   // patch used to measure how far the whole picture moved
  minStd: 7,         // below this the target patch is too plain to track
  minScore: 0.6,     // weakest match we still trust
  tol: 0.012,        // close enough (fraction of the picture)
  settleMs: 280,     // wait after a move for the motor to stop and the camera to catch up
  maxIter: 8,
  minStep: 0.03,     // shortest move worth sending
  stepGain: 0.9,     // go a bit short to avoid overshooting into gear slack
};
const grabCanvas = document.createElement("canvas");
const grabCtx = grabCanvas.getContext("2d", {willReadFrequently: true});
const sleep = ms => new Promise(r => setTimeout(r, ms));
if (gains.panLag === undefined) gains.panLag = 0.03;
if (gains.tiltLag === undefined) gains.tiltLag = 0.03;

function makeFrame(g, W, H) {           // grey image + integral images for fast window sums
  const S1 = W + 1, I = new Float64Array(S1 * (H + 1)), I2 = new Float64Array(S1 * (H + 1));
  for (let y = 0; y < H; y++) {
    let r = 0, r2 = 0;
    for (let x = 0; x < W; x++) {
      const v = g[y * W + x]; r += v; r2 += v * v;
      const k = (y + 1) * S1 + x + 1; I[k] = I[k - S1] + r; I2[k] = I2[k - S1] + r2;
    }
  }
  return {g, W, H, I, I2};
}
function grab() {
  const W = TRK.W, H = Math.round(W * video.videoHeight / video.videoWidth);
  grabCanvas.width = W; grabCanvas.height = H;
  grabCtx.drawImage(video, 0, 0, W, H);
  const px = grabCtx.getImageData(0, 0, W, H).data, g = new Float32Array(W * H);
  for (let i = 0, j = 0; i < g.length; i++, j += 4) g[i] = 0.299 * px[j] + 0.587 * px[j + 1] + 0.114 * px[j + 2];
  return makeFrame(g, W, H);
}
function frameReady() {
  return new Promise(r => video.requestVideoFrameCallback ? video.requestVideoFrameCallback(() => r()) : setTimeout(r, 40));
}
async function freshFrame() {
  await sleep(TRK.settleMs); await frameReady(); await frameReady();
  return grab();
}
// patch of size w x h centred on (cx, cy), zero-mean
function cutPatch(f, cx, cy, w, h) {
  const x0 = cx - (w >> 1), y0 = cy - (h >> 1), t = new Float32Array(w * h);
  let sum = 0;
  for (let y = 0; y < h; y++) for (let x = 0; x < w; x++) { const v = f.g[(y0 + y) * f.W + x0 + x]; t[y * w + x] = v; sum += v; }
  const mean = sum / t.length; let ss = 0;
  for (let i = 0; i < t.length; i++) { t[i] -= mean; ss += t[i] * t[i]; }
  return {t, w, h, norm: Math.sqrt(ss), std: Math.sqrt(ss / t.length)};
}
function ncc(f, p, x0, y0) {            // x0,y0 = top-left in f
  const {w, h, t} = p, n = w * h, W = f.W, g = f.g, S1 = W + 1;
  let dot = 0;
  for (let y = 0; y < h; y++) { const row = (y0 + y) * W + x0, tr = y * w; for (let x = 0; x < w; x++) dot += g[row + x] * t[tr + x]; }
  const a = y0 * S1 + x0, b = a + w, c = a + h * S1, d = c + w;
  const sum = f.I[d] - f.I[b] - f.I[c] + f.I[a], sum2 = f.I2[d] - f.I2[b] - f.I2[c] + f.I2[a];
  const varI = sum2 - sum * sum / n;
  return varI <= 1e-6 || p.norm < 1e-6 ? -1 : dot / (Math.sqrt(varI) * p.norm);
}
// best centre for patch p in f, searching around (px, py) +- (rx, ry)
function search(f, p, px, py, rx, ry) {
  const hw = p.w >> 1, hh = p.h >> 1;
  const xa = Math.max(hw, Math.round(px - rx)), xb = Math.min(f.W - p.w + hw, Math.round(px + rx));
  const ya = Math.max(hh, Math.round(py - ry)), yb = Math.min(f.H - p.h + hh, Math.round(py + ry));
  let best = {score: -2, x: Math.round(px), y: Math.round(py)};
  for (let y = ya; y <= yb; y += 2) for (let x = xa; x <= xb; x += 2) {
    const sc = ncc(f, p, x - hw, y - hh); if (sc > best.score) best = {score: sc, x, y};
  }
  const bx = best.x, by = best.y;       // refine at full resolution
  for (let y = Math.max(ya, by - 2); y <= Math.min(yb, by + 2); y++)
    for (let x = Math.max(xa, bx - 2); x <= Math.min(xb, bx + 2); x++) {
      const sc = ncc(f, p, x - hw, y - hh); if (sc > best.score) best = {score: sc, x, y};
    }
  return best;
}
// How far did the whole picture move from a to b? ex, ey = expected shift (px).
// Uses a big patch of a, chosen so it should still be in view in b.
function pictureShift(a, b, ex, ey) {
  const {GW, GH} = TRK, hw = GW >> 1, hh = GH >> 1;
  const cx = Math.round(Math.min(a.W - GW + hw - 1, Math.max(hw, a.W / 2 - ex)));
  const cy = Math.round(Math.min(a.H - GH + hh - 1, Math.max(hh, a.H / 2 - ey)));
  const p = cutPatch(a, cx, cy, GW, GH);
  if (p.std < 3) return null;           // camera covered / blank view
  let m = search(b, p, cx + ex, cy + ey, 16 + 0.8 * Math.abs(ex), 12 + 0.8 * Math.abs(ey));
  if (m.score < TRK.minScore) m = search(b, p, b.W / 2, b.H / 2, b.W, b.H);
  if (m.score < TRK.minScore) return null;
  return {sx: m.x - cx, sy: m.y - cy, score: m.score};
}
function showBox(fx, fy, lost) {
  const b = $("trk"), w = TRK.T / TRK.W * 1000, hh = w * video.videoWidth / video.videoHeight;
  b.setAttribute("x", fx * 1000 - w / 2); b.setAttribute("y", fy * 1000 - hh / 2);
  b.setAttribute("width", w); b.setAttribute("height", hh);
  b.classList.toggle("lost", !!lost); b.style.opacity = 1;
}
function hideBox(ms) { setTimeout(() => { $("trk").style.opacity = 0; }, ms || 0); }
async function waitStill(token) {
  const t0 = performance.now();
  for (;;) {
    const s = await api("/api/state");
    if (token !== aimToken) return false;
    if (s && !s.moving && !s.aiming) return true;
    if (performance.now() - t0 > 8000) return false;
    await sleep(40);
  }
}
function axisSecs(off, gain, lag) {
  const a = Math.abs(off);
  if (a <= TRK.tol) return 0;
  return Math.min(4, Math.max(TRK.minStep, a * gain * TRK.stepGain + lag));
}
function openLoop(dx, dy, fire) {
  const steps = [];
  if (Math.abs(dx) > 0.015) steps.push([dx > 0 ? "right" : "left", Math.abs(dx) * gains.pan + gains.panLag]);
  if (Math.abs(dy) > 0.015) steps.push([dy > 0 ? "down" : "up", Math.abs(dy) * gains.tilt + gains.tiltLag]);
  api("/api/aim", {steps, fire});
}

async function guidedAim(fx, fy, fire) {
  const token = ++aimToken;
  let f = grab();
  const h = TRK.T >> 1;
  const cx = Math.min(f.W - h - 1, Math.max(h, Math.round(fx * f.W)));
  const cy = Math.min(f.H - h - 1, Math.max(h, Math.round(fy * f.H)));
  const ox = fx * f.W - cx, oy = fy * f.H - cy;      // clicked point relative to the patch centre
  const tpl = cutPatch(f, cx, cy, TRK.T, TRK.T);
  const plain = tpl.std < TRK.minStd;                 // follow by picture motion only
  let x = cx, y = cy, stuck = {pan: 0, tilt: 0}, wrong = {pan: 0, tilt: 0};
  for (let it = 1; it <= TRK.maxIter; it++) {
    const tx = (x + ox) / f.W, ty = (y + oy) / f.H;
    if (tx < -0.02 || tx > 1.02 || ty < -0.02 || ty > 1.02) { hideBox(); say("Target went out of view", 3500); return; }
    showBox(x / f.W, y / f.H);
    const dx = tx - xh.x, dy = ty - xh.y;            // + = target right of / below the crosshair
    const ps = axisSecs(dx, gains.pan, gains.panLag), ts = axisSecs(dy, gains.tilt, gains.tiltLag);
    if (!ps && !ts) {
      say("On target" + (fire ? " - firing" : ""), 2500); hideBox(800);
      if (fire) api("/api/fire", {});
      return;
    }
    say(`Aiming… step ${it}`);
    const steps = [];
    if (ps) steps.push([dx > 0 ? "right" : "left", ps]);
    if (ts) steps.push([dy > 0 ? "down" : "up", ts]);
    await api("/api/aim", {steps});
    if (!(await waitStill(token))) { if (token === aimToken) say("Aim interrupted", 2500); hideBox(); return; }
    const nf = await freshFrame();
    if (token !== aimToken) { hideBox(); return; }

    // expected picture shift (opposite to the launcher's movement)
    const ex = ps ? -Math.sign(dx) * Math.max(0, ps - gains.panLag) / gains.pan * nf.W : 0;
    const ey = ts ? -Math.sign(dy) * Math.max(0, ts - gains.tiltLag) / gains.tilt * nf.H : 0;
    const sh = pictureShift(f, nf, ex, ey);
    if (!sh) { showBox(x / f.W, y / f.H, true); hideBox(1500); say("Lost track of the picture - click again", 4000); return; }
    let nx = x + sh.sx, ny = y + sh.sy;
    if (!plain) {                                     // fine-tune on the target itself
      const m = search(nf, tpl, nx, ny, 6, 6);
      if (m.score >= TRK.minScore) { nx = m.x; ny = m.y; }
    }
    // learn from how far a second of motor time really moved the picture
    const movedX = -sh.sx / nf.W * Math.sign(dx || 1), movedY = -sh.sy / nf.H * Math.sign(dy || 1);
    const learn = (secs, moved, expected, key, max) => {
      if (!secs) return;
      const lagKey = key + "Lag";
      if (moved < -0.02 && secs > 0.1) { wrong[key] += moved < -0.04 ? 2 : 1; return; }
      wrong[key] = 0;
      if (moved < 0.25 * expected) {                  // barely moved: short moves need more start-up time
        if (secs > 0.6) stuck[key]++;
        else gains[lagKey] = Math.min(0.25, gains[lagKey] + 0.02);
        return;
      }
      stuck[key] = 0;
      if (expected < 0.06 && moved > 1.6 * expected)  // small move overshot: less start-up time
        gains[lagKey] = Math.max(0, gains[lagKey] - 0.01);
      if (moved > 0.03 && secs > gains[lagKey] + 0.06) {
        const g = Math.min(max, Math.max(0.1, (secs - gains[lagKey]) / moved));
        gains[key] = gains[key] * 0.5 + g * 0.5;
      }
    };
    learn(ps, movedX, Math.abs(ex) / nf.W, "pan", 6);
    learn(ts, movedY, Math.abs(ey) / nf.H, "tilt", 4);
    store.set("gains", gains); showGains();
    if (wrong.pan >= 2 || wrong.tilt >= 2) {
      hideBox();
      say(`It turned the wrong way - press "Flip ${wrong.pan >= 2 ? "left/right" : "up/down"}" and try again`, 6000);
      return;
    }
    if (stuck.pan >= 2 || stuck.tilt >= 2) { hideBox(); say("Can't turn any further that way (end of travel?)", 4000); return; }
    f = nf; x = nx; y = ny;
  }
  hideBox(800); say("Close enough - stopped after " + TRK.maxIter + " steps", 3000);
}

$("cam").addEventListener("click", e => {
  if (e.target.closest(".off")) return;
  const r = $("cam").getBoundingClientRect();
  const fx = (e.clientX - r.left) / r.width, fy = (e.clientY - r.top) / r.height;
  if (e.shiftKey) { xh = {x: fx, y: fy}; store.set("crosshair", xh); drawCrosshair(); return; }
  if (!S.connected || S.firing) return;
  flashTarget(fx, fy);
  held = null; clearInterval(heartbeat);
  const fire = $("aimFire").checked;
  if ($("track").checked && video.videoWidth && video.readyState >= 2) {
    guidedAim(fx, fy, fire).catch(err => { say("Aim error: " + err.message, 5000); hideBox(); });
  } else {
    cancelAim();
    openLoop(fx - xh.x, fy - xh.y, fire);
  }
});

startCamera();

setInterval(() => { if (!dead) api("/api/state"); }, 120);
api("/api/state");
</script>
</body>
</html>
"""


def parse_args(argv=None):
    ap = argparse.ArgumentParser(description="Graphical missile launcher control panel")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--flip-tilt", action="store_true")
    ap.add_argument("--flip-pan", action="store_true")
    ap.add_argument("--fire-time", type=float, default=L.default_fire_time())
    ap.add_argument("--missiles", type=int)
    ap.add_argument("--model", choices=sorted(L.BY_NAME))
    ap.add_argument("--vid", type=L.hexint)
    ap.add_argument("--pid", type=L.hexint)
    ap.add_argument("--backend", choices=["auto", "libusb", "hid"], default="auto")
    ap.add_argument("--dry-run", action="store_true")
    return ap.parse_args(argv)


def start_server(args):
    """Open the launcher and bind the panel's web server on the first free
    port from args.port. Returns (controller, server, url), or None if no
    port is free. The caller runs server.serve_forever()."""
    ctl = Controller(args)
    server_ref = [None]
    for port in range(args.port, args.port + 20):
        try:
            server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(ctl, server_ref))
            break
        except OSError:
            continue
    else:
        return None
    server_ref[0] = server
    return ctl, server, "http://127.0.0.1:%d/" % server.server_address[1]


def main(argv=None):
    args = parse_args(argv)
    started = start_server(args)
    if started is None:
        print("Couldn't find a free port.")
        return 1
    ctl, server, url = started

    s = ctl.state()
    print("Launcher: %s" % (("%s (%s)" % (s["model"], s["ids"])) if s["connected"] else s["error"]))
    print("Control panel: %s" % url)
    print("Press Ctrl+C here (or Quit in the panel) to stop.")
    if not args.no_browser:
        threading.Timer(0.4, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        ctl.stop(cancel_fire=True)
        if ctl.launcher:
            ctl.launcher.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
