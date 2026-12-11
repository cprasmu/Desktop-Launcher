"""Draws the app icon (a crosshair target) and writes packaging/AppIcon.icns."""
import os
import shutil
import subprocess
import sys

import cv2
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))


def draw(size):
    s = 1024
    img = np.zeros((s, s, 4), np.uint8)
    # rounded square background, dark slate
    r, pad = 190, 80
    bg = (58, 46, 34, 255)  # BGRA
    cv2.rectangle(img, (pad + r, pad), (s - pad - r, s - pad), bg, -1)
    cv2.rectangle(img, (pad, pad + r), (s - pad, s - pad - r), bg, -1)
    for cx, cy in ((pad + r, pad + r), (s - pad - r, pad + r), (pad + r, s - pad - r), (s - pad - r, s - pad - r)):
        cv2.circle(img, (cx, cy), r, bg, -1, cv2.LINE_AA)
    c = s // 2
    orange, white = (40, 120, 245, 255), (240, 240, 240, 255)
    cv2.circle(img, (c, c), 300, orange, 44, cv2.LINE_AA)
    cv2.circle(img, (c, c), 170, white, 36, cv2.LINE_AA)
    cv2.circle(img, (c, c), 52, orange, -1, cv2.LINE_AA)
    for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
        cv2.line(img, (c + dx * 220, c + dy * 220), (c + dx * 390, c + dy * 390), white, 30, cv2.LINE_AA)
    return cv2.resize(img, (size, size), interpolation=cv2.INTER_AREA)


def main():
    iconset = os.path.join(HERE, "AppIcon.iconset")
    shutil.rmtree(iconset, ignore_errors=True)
    os.makedirs(iconset)
    for base in (16, 32, 128, 256, 512):
        cv2.imwrite(os.path.join(iconset, "icon_%dx%d.png" % (base, base)), draw(base))
        cv2.imwrite(os.path.join(iconset, "icon_%dx%d@2x.png" % (base, base)), draw(base * 2))
    out = os.path.join(HERE, "AppIcon.icns")
    subprocess.check_call(["iconutil", "-c", "icns", iconset, "-o", out])
    shutil.rmtree(iconset)
    print("wrote", out)


if __name__ == "__main__":
    sys.exit(main())
