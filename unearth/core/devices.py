"""Enumerate physical disks and volumes on Windows (works without admin rights;
reading their contents needs admin)."""
from __future__ import annotations

import struct
import sys
from dataclasses import dataclass, field

BUS_TYPES = {
    1: "SCSI", 2: "ATAPI", 3: "ATA", 4: "1394", 5: "SSA", 6: "Fibre", 7: "USB", 8: "RAID",
    9: "iSCSI", 10: "SAS", 11: "SATA", 12: "SD", 13: "MMC", 14: "Virtual",
    15: "File-backed virtual", 16: "Storage Spaces", 17: "NVMe", 18: "SCM", 19: "UFS",
}


@dataclass
class VolumeInfo:
    letter: str
    path: str            # \\.\C:
    label: str
    filesystem: str
    size: int
    free: int
    drive_type: str
    disk_number: int | None = None
    disk_offset: int | None = None
    bitlocker: bool = False


@dataclass
class DiskInfo:
    number: int
    path: str            # \\.\PhysicalDrive0
    model: str
    serial: str
    bus: str
    size: int
    sector_size: int
    removable: bool
    ssd: bool | None     # None = unknown
    trim: bool | None
    volumes: list[VolumeInfo] = field(default_factory=list)

    @property
    def title(self) -> str:
        return f"Disk {self.number}: {self.model or 'Unknown'}"


def is_admin() -> bool:
    if sys.platform != "win32":
        import os
        return os.geteuid() == 0  # type: ignore[attr-defined]
    import ctypes
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def relaunch_as_admin(args: list[str], cwd: str | None = None) -> bool:
    """Ask Windows (UAC) to restart this program elevated. Returns True if launched.

    `cwd` matters: an elevated process otherwise starts in C:\\Windows\\System32, where
    `python -m unearth` cannot find the package."""
    if sys.platform != "win32":
        return False
    import ctypes
    import subprocess
    params = subprocess.list2cmdline(args)
    rc = ctypes.windll.shell32.ShellExecuteW(None, "runas", sys.executable, params, cwd, 1)
    return rc > 32


if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    from .source import close_handle, ioctl, open_device_handle

    IOCTL_STORAGE_QUERY_PROPERTY = 0x2D1400
    IOCTL_DISK_GET_DRIVE_GEOMETRY_EX = 0x700A0
    IOCTL_VOLUME_GET_VOLUME_DISK_EXTENTS = 0x560000

    def _query_property(h, prop_id: int, size: int = 1024) -> bytes | None:
        return ioctl(h, IOCTL_STORAGE_QUERY_PROPERTY, size, struct.pack("<III", prop_id, 0, 0))

    def _cstr(buf: bytes, off: int) -> str:
        if not off or off >= len(buf):
            return ""
        end = buf.find(b"\0", off)
        return buf[off:end if end >= 0 else None].decode("ascii", "replace").strip()

    def _disk_info(n: int) -> DiskInfo | None:
        path = f"\\\\.\\PhysicalDrive{n}"
        try:
            h = open_device_handle(path, 0)  # 0 = metadata only, no admin needed
        except OSError:
            return None
        try:
            geo = ioctl(h, IOCTL_DISK_GET_DRIVE_GEOMETRY_EX, 256)
            if not geo or len(geo) < 32:
                return None
            sector = struct.unpack_from("<I", geo, 20)[0]
            size = struct.unpack_from("<q", geo, 24)[0]
            model = serial = ""
            bus = "?"
            removable = False
            desc = _query_property(h, 0)
            if desc and len(desc) >= 32:
                removable = bool(desc[10])
                v_off, p_off, _r_off, s_off, bus_t = struct.unpack_from("<IIIII", desc, 12)
                vendor, product = _cstr(desc, v_off), _cstr(desc, p_off)
                model = " ".join(x for x in (vendor, product) if x)
                serial = _cstr(desc, s_off)
                bus = BUS_TYPES.get(bus_t, str(bus_t))
            ssd = trim = None
            seek = _query_property(h, 7, 12)
            if seek and len(seek) >= 9:
                ssd = not bool(seek[8])
            tr = _query_property(h, 8, 12)
            if tr and len(tr) >= 9:
                trim = bool(tr[8])
            return DiskInfo(n, path, model, serial, bus, size, sector, removable, ssd, trim)
        finally:
            close_handle(h)

    def _volumes() -> list[VolumeInfo]:
        k32 = ctypes.windll.kernel32
        out = []
        mask = k32.GetLogicalDrives()
        types = {0: "Unknown", 1: "No root", 2: "Removable", 3: "Fixed", 4: "Network", 5: "CD/DVD", 6: "RAM disk"}
        for i in range(26):
            if not mask & (1 << i):
                continue
            letter = chr(65 + i)
            root = f"{letter}:\\"
            dtype = k32.GetDriveTypeW(root)
            if dtype in (1, 4):
                continue
            label = ctypes.create_unicode_buffer(261)
            fsname = ctypes.create_unicode_buffer(261)
            ok = k32.GetVolumeInformationW(root, label, 261, None, None, None, fsname, 261)
            total = ctypes.c_ulonglong()
            free = ctypes.c_ulonglong()
            k32.GetDiskFreeSpaceExW(root, None, ctypes.byref(total), ctypes.byref(free))
            vi = VolumeInfo(letter, f"\\\\.\\{letter}:", label.value if ok else "",
                            fsname.value if ok else "RAW/unreadable", total.value, free.value,
                            types.get(dtype, "?"))
            try:
                h = open_device_handle(vi.path, 0)
                try:
                    ext = ioctl(h, IOCTL_VOLUME_GET_VOLUME_DISK_EXTENTS, 8 + 24 * 8)
                    if ext and struct.unpack_from("<I", ext, 0)[0] >= 1:
                        vi.disk_number, _pad, vi.disk_offset, length = struct.unpack_from("<IIqq", ext, 8)
                        if not vi.size:
                            vi.size = length
                finally:
                    close_handle(h)
            except OSError:
                pass
            out.append(vi)
        return out

    def list_disks() -> list[DiskInfo]:
        disks = [d for d in (_disk_info(n) for n in range(64)) if d]
        vols = _volumes()
        by_num = {d.number: d for d in disks}
        for v in vols:
            if v.disk_number in by_num:
                by_num[v.disk_number].volumes.append(v)
        for d in disks:
            d.volumes.sort(key=lambda v: v.disk_offset or 0)
        return disks

    def list_volumes() -> list[VolumeInfo]:
        return _volumes()

else:  # pragma: no cover
    def list_disks() -> list[DiskInfo]:
        return []

    def list_volumes() -> list[VolumeInfo]:
        return []
