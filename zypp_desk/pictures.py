# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Jordi Relats and contributors
"""Pictures from outside (the screenshots of a program, the icon inside an AppImage), before the window draws them.

A small file can hold a huge picture, and an SVG is a drawing with orders: 2 KB of them can take hours to paint, in
the thread of the window. So a picture has a limit of points, and an SVG is painted by another process, with a limit
of time and of memory, into a PNG that is what the window shows (and the menu of the desktop)."""
import os
import subprocess
import sys

from PySide6.QtGui import QImageReader

KINDS = {"png", "jpg", "jpeg", "webp", "gif", "avif", "bmp", "ico"}  # drawings and documents (svg, pdf) are not here
MAX_POINTS = 50_000_000  # a screen of 8K has 33 million: 200 MB of memory at most
SVG_SECONDS = 5

_PAINT = r"""
import resource, sys
resource.setrlimit(resource.RLIMIT_CPU, (int(sys.argv[1]),) * 2)
resource.setrlimit(resource.RLIMIT_AS, (1 << 30,) * 2)
from PySide6.QtCore import QBuffer, QByteArray, QSize, Qt
from PySide6.QtGui import QGuiApplication, QImageReader
app = QGuiApplication(["icon"])
data = QByteArray(sys.stdin.buffer.read())
buf = QBuffer(data)
buf.open(QBuffer.OpenModeFlag.ReadOnly)
r = QImageReader(buf, QByteArray(b"svg"))
size = r.size()
if not size.isValid() or size.isEmpty():
    size = QSize(256, 256)
r.setScaledSize(size.scaled(256, 256, Qt.AspectRatioMode.KeepAspectRatio).expandedTo(QSize(1, 1)))
sys.exit(0 if r.read().save(sys.argv[2], "PNG") else 1)
"""


def can_show(path):
    """Whether the picture of a file can be drawn in the window: of a known kind (by what it has inside, not by its
    name), and not a huge one. Only its first bytes are read."""
    r = QImageReader(str(path))
    r.setDecideFormatFromContent(True)
    size = r.size()
    return (bytes(r.format().data()).decode("ascii", "replace").lower() in KINDS and size.isValid()
            and 0 < size.width() * size.height() <= MAX_POINTS)


def paint_svg(data, target):
    """Paint an SVG (its bytes) into a PNG of 256 points at most, by another process. Whether it could be done."""
    try:
        p = subprocess.run([sys.executable or "python3", "-I", "-c", _PAINT, str(SVG_SECONDS), str(target)],
                           input=data, capture_output=True, timeout=SVG_SECONDS * 3,
                           env=dict(os.environ, QT_QPA_PLATFORM="offscreen", QT_LOGGING_RULES="*=false"))
        ok = p.returncode == 0 and can_show(target)
    except (OSError, subprocess.SubprocessError):
        ok = False
    if not ok:
        try:
            os.unlink(target)
        except OSError:
            pass
    return ok
