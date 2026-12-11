#!/usr/bin/env python3
"""
Smoke test for the MCP server: starts mcp_server.py the way Claude does
(over stdio) and calls its tools.

  python3 mcp_test.py           dry run: no launcher needed, nothing moves
  python3 mcp_test.py --real    the real launcher: status and two small
                                moves (left then right, 0.3 s). Never fires.
  python3 mcp_test.py --app     test the built Missile Launcher.app instead

Exits 0 when every check passes.
"""

import asyncio
import json
import os
import sys
import time

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

HERE = os.path.dirname(os.path.abspath(__file__))
REAL = "--real" in sys.argv

DRY_STEPS = [
    ("launcher_status", {}, True),
    ("move", {"direction": "left", "seconds": 0.3}, True),
    ("aim", {"steps": [{"direction": "right", "seconds": 0.2},
                       {"direction": "up", "seconds": 0.1}]}, True),
    ("fire", {"count": 1}, True),
    ("reload", {}, True),
    ("stop", {}, True),
    ("move", {"direction": "sideways"}, False),  # must be refused
]
REAL_STEPS = [
    ("launcher_status", {}, True),
    ("move", {"direction": "left", "seconds": 0.3}, True),
    ("move", {"direction": "right", "seconds": 0.3}, True),
    ("stop", {}, True),
]


def short(result):
    parts = []
    for c in result.content:
        text = getattr(c, "text", None)
        if text is None:
            parts.append("<%s>" % c.type)
            continue
        try:
            d = json.loads(text)
            keys = ("via", "connected", "darts_left", "moved", "fired", "error", "warning")
            parts.append(", ".join("%s=%s" % (k, d[k]) for k in keys if k in d))
        except ValueError:
            parts.append(text[:120])
    return "; ".join(parts)


async def main():
    if "--app" in sys.argv:
        command = os.path.join(HERE, "dist", "Missile Launcher.app", "Contents", "MacOS", "Missile Launcher")
        args = ["--mcp"]
    else:
        command, args = sys.executable, [os.path.join(HERE, "mcp_server.py")]
    args += [] if REAL else ["--dry-run"]
    print("Server: %s %s" % (command, " ".join(args)))
    params = StdioServerParameters(command=command, args=args, cwd=HERE)
    failures = 0
    async with stdio_client(params) as (r, w):
        async with ClientSession(r, w) as s:
            await s.initialize()
            tools = sorted(t.name for t in (await s.list_tools()).tools)
            print("Tools: %s\n" % ", ".join(tools))
            for name, a, should_work in (REAL_STEPS if REAL else DRY_STEPS):
                t = time.time()
                res = await s.call_tool(name, a)
                ok = (not res.is_error) == should_work
                failures += not ok
                print("%s  %-16s %-48s %.1fs  %s" % (
                    "PASS" if ok else "FAIL", name, json.dumps(a)[:48],
                    time.time() - t, short(res)))
    print("\n%s" % ("All checks passed." if not failures else "%d check(s) failed." % failures))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
