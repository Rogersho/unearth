"""Real-image tests: FAT images are formatted and written by pyfatfs (an independent
implementation), files are deleted through it, and Unearth must find and recover them."""
from __future__ import annotations

import hashlib
import io
import os
import random
import sqlite3
import wave
import zipfile

import pytest

from unearth.core.carver import carve
from unearth.core.partitions import list_partitions, partition_source
from unearth.core.recover import recover
from unearth.core.source import FileSource
from unearth.fs import scan_volume


def _payload(n: int, seed: int) -> bytes:
    rnd = random.Random(seed)
    return bytes(rnd.getrandbits(8) for _ in range(n))


def make_fat_image(path: str, fat_type: int, size: int):
    from fs.osfs import OSFS  # noqa: F401  (pyfilesystem2, installed with pyfatfs)
    from pyfatfs.PyFat import PyFat
    from pyfatfs.PyFatFS import PyFatFS
    with open(path, "wb") as fh:
        fh.truncate(size)
    pf = PyFat()
    pf.mkfs(path, fat_type, size=size, label="UNEARTHTST")
    pf.close()
    files = {
        "/keep.txt": b"hello unearth " * 100,
        "/Photos/holiday picture 2024.bin": _payload(150_000, 1),
        "/Photos/second.bin": _payload(9_000, 2),
        "/Docs/report final version.dat": _payload(40_000, 3),
        "/Docs/notes.txt": b"meeting notes\n" * 500,
    }
    fsys = PyFatFS(path)
    fsys.makedir("/Photos")
    fsys.makedir("/Docs")
    for p, data in files.items():
        with fsys.openbin(p, "w") as fh:
            fh.write(data)
    fsys.close()
    deleted = ["/Photos/holiday picture 2024.bin", "/Docs/report final version.dat"]
    for p in deleted:
        windows_style_delete(path, p.rsplit("/", 1)[1])
    return files, deleted


def windows_style_delete(path: str, long_name: str) -> None:
    """Delete a file the way Windows does: mark its LFN + 8.3 directory entries with
    0xE5 and zero its FAT chain in every FAT copy. The data clusters are left alone.
    (pyfatfs's own remove() rewrites the whole directory, which Windows never does.)"""
    import struct
    from unearth.fs.fat import FATVolume
    img = bytearray(open(path, "rb").read())
    vol = FATVolume(FileSource(path))
    head = long_name[:5].encode("utf-16-le")
    pos = 0
    while True:
        pos = img.find(head, pos + 1)
        if pos < 0:
            raise AssertionError(f"{long_name} not in image")
        ent = pos - 1
        if ent % 32 == 0 and img[ent + 11] == 0x0F:
            break
    i = ent
    while img[i + 11] == 0x0F:           # LFN entries, then the 8.3 entry
        img[i] = 0xE5
        i += 32
    img[i] = 0xE5
    hi, lo = struct.unpack_from("<H", img, i + 20)[0], struct.unpack_from("<H", img, i + 26)[0]
    start = (hi << 16 | lo) if vol.kind == "FAT32" else lo
    chain = vol.chain(start)
    for copy in range(vol.nfats):
        base = (vol.reserved + copy * vol.fatsz) * vol.bps
        for c in chain:
            if vol.kind == "FAT32":
                struct.pack_into("<I", img, base + c * 4, 0)
            elif vol.kind == "FAT16":
                struct.pack_into("<H", img, base + c * 2, 0)
            else:
                off = base + c + c // 2
                v = struct.unpack_from("<H", img, off)[0]
                v = (v & 0x000F) if c & 1 else (v & 0xF000)
                struct.pack_into("<H", img, off, v)
    open(path, "wb").write(bytes(img))


@pytest.mark.parametrize("fat_type,size", [(12, 4 << 20), (16, 32 << 20), (32, 64 << 20)])
def test_fat_deleted_recovery(tmp_path, fat_type, size):
    img = str(tmp_path / f"fat{fat_type}.img")
    files, deleted = make_fat_image(img, fat_type, size)
    src = FileSource(img)
    parts = list_partitions(src)
    assert len(parts) == 1 and parts[0].fs in ("FAT", "FAT32")
    res = scan_volume(partition_source(src, parts[0]), parts[0].fs)
    assert res.fs_type == f"FAT{fat_type}"
    found = {e.path: e for e in res.root.walk() if not e.is_dir}
    # live files are listed and readable
    for p in ("/keep.txt", "/Docs/notes.txt", "/Photos/second.bin"):
        assert p in found and not found[p].deleted
        assert b"".join(found[p].iter_content()) == files[p]
    # deleted files are found with long names, and their content is intact
    for p in deleted:
        assert p in found, f"{p} not found; have {sorted(found)}"
        e = found[p]
        assert e.deleted
        assert b"".join(e.iter_content()) == files[p]
    # recover to disk + report
    out = tmp_path / "out"
    rep = recover([res.root], str(out), deleted_only=True)
    assert {r.status for r in rep} == {"ok"}
    got = (out / "Photos" / "holiday picture 2024.bin").read_bytes()
    assert hashlib.sha256(got).digest() == hashlib.sha256(files[deleted[0]]).digest()
    assert list(out.glob("unearth-report-*.csv"))


def _real_files(tmp_path):
    """Generate real files in many formats using real encoders."""
    from PySide6.QtCore import QBuffer, QByteArray, QIODevice
    from PySide6.QtGui import QColor, QGuiApplication, QImage, QPainter, QPdfWriter
    QGuiApplication.instance() or QGuiApplication([])
    out = {}
    img = QImage(320, 240, QImage.Format_RGB32)
    for y in range(240):
        for x in range(320):
            img.setPixelColor(x, y, QColor((x * 7) % 256, (y * 3) % 256, (x * y) % 256))
    for fmt in ("JPG", "PNG", "BMP", "GIF"):
        ba = QByteArray()
        buf = QBuffer(ba)
        buf.open(QIODevice.WriteOnly)
        if img.save(buf, fmt):
            out[fmt.lower()] = bytes(ba.data())
    pdf_path = str(tmp_path / "x.pdf")
    w = QPdfWriter(pdf_path)
    p = QPainter(w)
    p.drawText(100, 100, "Unearth carving test")
    p.end()
    out["pdf"] = open(pdf_path, "rb").read()
    z = io.BytesIO()
    with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
        zf.writestr("word/document.xml", "<w:document>" + "text " * 2000 + "</w:document>")
    out["docx"] = z.getvalue()
    db = str(tmp_path / "x.sqlite")
    con = sqlite3.connect(db)
    con.execute("create table t(a, b)")
    con.executemany("insert into t values(?, ?)", [(i, "row" * 20) for i in range(3000)])
    con.commit()
    con.close()
    out["sqlite"] = open(db, "rb").read()
    wv = io.BytesIO()
    with wave.open(wv, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(8000)
        wf.writeframes(_payload(40_000, 9))
    out["wav"] = wv.getvalue()
    return out


def test_carving_real_formats(tmp_path):
    files = _real_files(tmp_path)
    assert {"jpg", "png", "bmp", "pdf", "docx", "sqlite", "wav"} <= set(files)
    # Lay files out sector-aligned with random junk in between, like a wiped disk
    img = bytearray()
    layout = {}
    rnd = random.Random(5)
    for ext, data in files.items():
        junk = bytes(rnd.getrandbits(8) for _ in range(512 * rnd.randint(1, 8)))
        img += junk.replace(b"\xff\xd8\xff", b"\x00\xd8\xff")  # no false JPEG headers in junk
        layout[len(img)] = (ext, data)
        img += data
        img += b"\0" * (-len(img) % 512)
    img += b"\0" * 4096
    path = tmp_path / "carve.img"
    path.write_bytes(bytes(img))
    res = carve(FileSource(str(path)))
    carved = {e.record_id: e for e in res.root.walk() if not e.is_dir}
    for off, (ext, data) in layout.items():
        assert off in carved, f"{ext} at {off} not carved"
        e = carved[off]
        assert e.size == len(data), f"{ext}: size {e.size} != {len(data)}"
        assert e.extension == ext
        assert b"".join(e.iter_content()) == data
