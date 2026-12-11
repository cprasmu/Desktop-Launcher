# PyInstaller spec for "Missile Launcher.app". Build with: bash build_app.sh
import os
from PyInstaller.utils.hooks import collect_all, collect_submodules

ROOT = os.path.abspath(os.path.join(SPECPATH, ".."))

datas, binaries, hidden = [], [], []
for pkg in ("libusb_package", "hid"):  # libusb dylib; hidapi extension
    d, b, h = collect_all(pkg)
    datas += d; binaries += b; hidden += h
hidden += collect_submodules("mcp", filter=lambda n: not n.startswith("mcp.cli")) + ["usb.backend.libusb1", "gui", "mcp_server", "launcher"]

a = Analysis(
    [os.path.join(ROOT, "app.py")],
    pathex=[ROOT],
    datas=datas,
    binaries=binaries,
    hiddenimports=hidden,
    excludes=["tkinter", "matplotlib", "IPython", "pytest"],
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, [],
    exclude_binaries=True,
    name="Missile Launcher",
    console=False,
    argv_emulation=False,
)
coll = COLLECT(exe, a.binaries, a.datas, name="Missile Launcher")
app = BUNDLE(
    coll,
    name="Missile Launcher.app",
    icon=os.path.join(SPECPATH, "AppIcon.icns"),
    bundle_identifier="local.missile-launcher",
    version="1.0",
    info_plist={
        "CFBundleDisplayName": "Missile Launcher",
        "LSUIElement": True,  # menu bar only, no Dock icon
        "LSMinimumSystemVersion": "12.0",
        "NSCameraUsageDescription":
            "Lets Claude take a picture with the webcam on the launcher to aim it.",
        "NSHighResolutionCapable": True,
    },
)
