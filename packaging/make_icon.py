"""Render assets/logo.svg into a multi-size Windows icon (assets/unearth.ico)."""
import os
import struct
import sys

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, Qt
from PySide6.QtGui import QGuiApplication, QImage, QPainter
from PySide6.QtSvg import QSvgRenderer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
app = QGuiApplication(sys.argv[:1])
r = QSvgRenderer(os.path.join(ROOT, "assets", "logo.svg"))
pngs = []
for size in (16, 24, 32, 48, 64, 128, 256):
    img = QImage(size, size, QImage.Format_ARGB32)
    img.fill(Qt.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing)
    r.render(p)
    p.end()
    ba = QByteArray()
    buf = QBuffer(ba)
    buf.open(QIODevice.WriteOnly)
    img.save(buf, "PNG")
    pngs.append((size, bytes(ba)))
# ICO container with PNG-compressed entries (supported since Windows Vista)
out = struct.pack("<HHH", 0, 1, len(pngs))
offset = 6 + 16 * len(pngs)
for size, data in pngs:
    out += struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(data), offset)
    offset += len(data)
out += b"".join(d for _s, d in pngs)
with open(os.path.join(ROOT, "assets", "unearth.ico"), "wb") as fh:
    fh.write(out)
print("wrote assets/unearth.ico")
