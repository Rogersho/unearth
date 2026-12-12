"""Formatted / damaged NTFS: files must come back with names, folders and exact content."""
import io
import random
import struct

from tests.ntfs_builder import Volume, mft_record
from unearth.core.deepscan import deep_scan
from unearth.core.source import FileSource

DISK_OFFSET = 1 << 20  # volume starts 1 MiB into the disk, after an MBR


def _jpeg() -> bytes:
    from PySide6.QtCore import QBuffer, QByteArray, QIODevice
    from PySide6.QtGui import QColor, QGuiApplication, QImage
    QGuiApplication.instance() or QGuiApplication([])
    img = QImage(64, 48, QImage.Format_RGB32)
    img.fill(QColor(200, 80, 40))
    ba = QByteArray()
    buf = QBuffer(ba)
    buf.open(QIODevice.WriteOnly)
    img.save(buf, "JPG")
    return bytes(ba.data())


def build(tmp_path, *, format_it: bool, wipe_boot: bool):
    rnd = random.Random(3)
    vol = Volume(32 << 20)
    files = {
        "/Photos/beach holiday.jpg": _jpeg(),
        "/Photos/2024/family dinner.bin": bytes(rnd.getrandbits(8) for _ in range(90_000)),
        "/Documents/thesis final v3.bin": bytes(rnd.getrandbits(8) for _ in range(200_000)),
        "/notes.txt": b"tiny resident note",
    }
    vol.put_record(64, mft_record(64, "Photos", 5, is_dir=True))
    vol.put_record(65, mft_record(65, "2024", 64, is_dir=True))
    vol.put_record(66, mft_record(66, "Documents", 5, is_dir=True))
    num = 70
    for path, data in files.items():
        parent = {"/Photos": 64, "/Photos/2024": 65, "/Documents": 66, "": 5}[path.rsplit("/", 1)[0]]
        name = path.rsplit("/", 1)[1]
        if len(data) < 600:
            rec = mft_record(num, name, parent, data=data, size=len(data))
        else:
            runs = vol.alloc(data, fragments=3 if "thesis" in name else 1)
            rec = mft_record(num, name, parent, runs=runs, size=len(data))
        vol.put_record(num, rec)
        num += 1
    vol.system_records(256)
    if format_it:
        vol.quick_format()
    if wipe_boot:
        vol.img[0:512] = b"\0" * 512
        vol.img[-512:] = b"\0" * 512
    disk = bytearray(DISK_OFFSET) + vol.img + bytearray(1 << 20)
    if not wipe_boot:  # an MBR pointing at the volume
        struct.pack_into("<B3sB3sII", disk, 446, 0, b"\0" * 3, 0x07, b"\0" * 3,
                         DISK_OFFSET // 512, len(vol.img) // 512)
        disk[510:512] = b"\x55\xaa"
    path = tmp_path / "disk.img"
    path.write_bytes(bytes(disk))
    return str(path), files


def _check(res, files, conf=("Good",)):
    lost = [c for c in res.root.children if c.name.startswith("Lost NTFS files")]
    assert len(lost) == 1, [c.name for c in res.root.children]
    tree = lost[0]
    found = {e.path[len(tree.path):]: e for e in tree.walk() if not e.is_dir}
    for path, data in files.items():
        assert path in found, f"{path} missing; have {sorted(found)}"
        e = found[path]
        assert e.deleted and e.size == len(data)
        assert b"".join(e.iter_content()) == data, path
        assert e.confidence in conf, (path, e.confidence)
    return tree


def test_quick_formatted_volume(tmp_path):
    path, files = build(tmp_path, format_it=True, wipe_boot=False)
    res = deep_scan(FileSource(path))
    _check(res, files)
    # the JPEG is also recognised by content; it must not be listed twice
    carved = [e for e in res.root.walk() if not e.is_dir and e.path.startswith("/Found by content")]
    assert not any(e.extension == "jpg" for e in carved)


def test_boot_sector_and_partition_table_destroyed(tmp_path):
    path, files = build(tmp_path, format_it=False, wipe_boot=True)
    res = deep_scan(FileSource(path))
    # Geometry comes from the old $MFT/$MFTMirr records. With no current file system there
    # is no free-space map to check against, so the honest rating is "Fair".
    tree = _check(res, files, conf=("Fair", "Good"))  # resident files (data inside the record) are Good
    assert "old $MFT record" in tree.note
