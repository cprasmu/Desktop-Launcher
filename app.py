#!/usr/bin/env python3
"""
Entry point of "Missile Launcher.app" (built by build_app.sh).

Double-clicked, it runs as a menu-bar app: a target icon in the menu bar,
the control panel served on 127.0.0.1 and opened in the browser. Double-click
the app again, or choose Open Control Panel, to bring the panel back.

The same executable also does the other jobs, so the app is all you need:
  Missile Launcher --mcp [options]   MCP server for Claude (stdio)
  Missile Launcher calibrate         any launcher.py command (list, fire, ...)
"""

import os
import sys
import tempfile
import threading
import webbrowser

import launcher as L  # first, on the main thread: binds hidapi to it (see launcher.py)

CLI_COMMANDS = ("ui", "list", "up", "down", "left", "right", "fire", "stop", "calibrate")


def exe_path():
    return os.path.abspath(sys.executable if getattr(sys, "frozen", False) else __file__)


def mcp_config():
    if getattr(sys, "frozen", False):
        cmd, args = exe_path(), ["--mcp"]
    else:
        cmd, args = sys.executable, [exe_path(), "--mcp"]
    import json
    return json.dumps({"mcpServers": {"missile-launcher": {"command": cmd, "args": args}}}, indent=2)


def run_menubar(argv):
    import gui
    from AppKit import (NSApplication, NSApplicationActivationPolicyAccessory, NSImage,
                        NSMenu, NSMenuItem, NSPasteboard, NSPasteboardTypeString,
                        NSStatusBar, NSVariableStatusItemLength, NSAlert)
    from Foundation import NSObject
    from PyObjCTools import AppHelper

    args = gui.parse_args(argv + ["--no-browser"])
    started = gui.start_server(args)
    if started is None:
        print("Couldn't find a free port.", file=sys.stderr)
        return 1
    ctl, server, url = started

    # The panel's Reconnect should also pick up a fresh calibration
    plain_connect = ctl.connect

    def connect():
        ctl.args.fire_time = L.default_fire_time()
        plain_connect()
    ctl.connect = connect

    def shutdown():
        try:
            ctl.stop(cancel_fire=True)
            if ctl.launcher:
                ctl.launcher.close()
        except Exception:
            pass

    class Delegate(NSObject):
        def applicationDidFinishLaunching_(self, _n):
            bar = NSStatusBar.systemStatusBar()
            self.item = bar.statusItemWithLength_(NSVariableStatusItemLength)
            img = NSImage.imageWithSystemSymbolName_accessibilityDescription_("scope", "Missile Launcher")
            if img is not None:
                img.setTemplate_(True)
                self.item.button().setImage_(img)
            else:
                self.item.button().setTitle_("ML")

            menu = NSMenu.alloc().init()
            menu.setDelegate_(self)
            self.status = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_("", None, "")
            self.status.setEnabled_(False)
            menu.addItem_(self.status)
            menu.addItem_(NSMenuItem.separatorItem())
            for title, sel, key in (
                ("Open Control Panel", "openPanel:", "o"),
                ("Reconnect Launcher", "reconnect:", "r"),
                ("Calibrate Fire Time…", "calibrate:", ""),
                ("Copy Claude MCP Config", "copyMcp:", ""),
                (None, None, None),
                ("Quit Missile Launcher", "quit:", "q"),
            ):
                if title is None:
                    menu.addItem_(NSMenuItem.separatorItem())
                    continue
                it = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(title, sel, key)
                it.setTarget_(self)
                menu.addItem_(it)
            self.item.setMenu_(menu)
            self.menuWillOpen_(menu)

            threading.Thread(target=self.serve, daemon=True).start()
            webbrowser.open(url)

        def serve(self):
            server.serve_forever()  # returns when the panel's Quit button is used
            AppHelper.callAfter(NSApplication.sharedApplication().terminate_, None)

        # Double-clicking the app while it runs lands here
        def applicationShouldHandleReopen_hasVisibleWindows_(self, _app, _flag):
            webbrowser.open(url)
            return True

        def applicationWillTerminate_(self, _n):
            shutdown()

        def menuWillOpen_(self, _menu):
            s = ctl.state()
            if s["connected"]:
                text = "%s · %d/%d darts" % (s["model"], s["missiles"], s["capacity"])
            else:
                text = (s["error"] or "Launcher not connected")[:70]
            self.status.setTitle_(text)

        def openPanel_(self, _sender):
            webbrowser.open(url)

        def reconnect_(self, _sender):
            ctl.connect()

        def calibrate_(self, _sender):
            # calibrate needs the launcher to itself and a terminal for Enter presses
            with ctl.lock:
                ctl.stop(cancel_fire=True)
                if ctl.launcher:
                    ctl.launcher.close()
                    ctl.launcher = None
                ctl.error = "Released for calibration. Choose Reconnect when it's done."
            if getattr(sys, "frozen", False):
                cmd = "'%s' calibrate" % exe_path()
            else:
                cmd = "'%s' '%s' calibrate" % (sys.executable, exe_path())
            fd, script = tempfile.mkstemp(prefix="missile-calibrate-", suffix=".command")
            with os.fdopen(fd, "w") as f:
                f.write("#!/bin/bash\nclear\n%s\necho\necho 'Done. Close this window, then "
                        "choose Reconnect Launcher in the menu bar.'\nrm -f \"$0\"\n" % cmd)
            os.chmod(script, 0o755)
            os.system("open -a Terminal '%s'" % script)

        def copyMcp_(self, _sender):
            pb = NSPasteboard.generalPasteboard()
            pb.clearContents()
            pb.setString_forType_(mcp_config(), NSPasteboardTypeString)
            alert = NSAlert.alloc().init()
            alert.setMessageText_("Claude MCP config copied")
            alert.setInformativeText_(
                "Paste it into .mcp.json (Claude Code) or into "
                "~/Library/Application Support/Claude/claude_desktop_config.json "
                "(Claude Desktop). While this app runs, Claude's commands go "
                "through it and show up in the control panel.")
            NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
            alert.runModal()

        def quit_(self, _sender):
            NSApplication.sharedApplication().terminate_(None)

    app = NSApplication.sharedApplication()
    app.setActivationPolicy_(NSApplicationActivationPolicyAccessory)  # menu bar only
    delegate = Delegate.alloc().init()
    app.setDelegate_(delegate)
    try:
        AppHelper.runEventLoop()
    finally:
        shutdown()
    return 0


def main():
    argv = [a for a in sys.argv[1:] if not a.startswith("-psn_")]  # Finder adds -psn_ on old macOS
    if argv[:1] == ["--mcp"]:
        import mcp_server
        return mcp_server.main(argv[1:])
    if any(a in CLI_COMMANDS for a in argv):  # options may come before the command
        return L.main(argv)
    return run_menubar(argv)


if __name__ == "__main__":
    sys.exit(main())
