"""Read-only block sources: physical disks, volumes, image files, and sub-ranges.

Every source is opened read-only. Nothing in Unearth ever writes to a source.
"""
from __future__ import annotations

import os
import sys
import threading
from collections import OrderedDict

CACHE_BLOCK = 256 * 1024
CACHE_BLOCKS = 64  # 16 MiB


class SourceError(IOError):
    pass


class BlockSource:
    """Abstract random-access, read-only byte source."""

    name: str = "?"
    size: int = 0
    sector_size: int = 512

    def __init__(self) -> None:
        self._cache: OrderedDict[int, bytes] = OrderedDict()
        self._lock = threading.RLock()
        self.bad_sectors: set[int] = set()

    # -- subclasses implement this: read exactly aligned ranges ---------------
    def _raw_read(self, offset: int, length: int) -> bytes:  # pragma: no cover
        raise NotImplementedError

    def close(self) -> None:
        pass

    # -- public API -------------------------------------------------------------
    def read(self, offset: int, length: int) -> bytes:
        """Read `length` bytes at `offset`. Out-of-range bytes are omitted;
        unreadable sectors are returned as zeros and recorded in bad_sectors."""
        if offset < 0 or length <= 0 or offset >= self.size:
            return b""
        length = min(length, self.size - offset)
        if length >= CACHE_BLOCK * 4:
            return self._read_uncached(offset, length)
        out = bytearray()
        pos = offset
        end = offset + length
        with self._lock:
            while pos < end:
                blk = pos // CACHE_BLOCK
                data = self._cache.get(blk)
                if data is None:
                    start = blk * CACHE_BLOCK
                    data = self._read_uncached(start, min(CACHE_BLOCK, self.size - start))
                    self._cache[blk] = data
                    if len(self._cache) > CACHE_BLOCKS:
                        self._cache.popitem(last=False)
                else:
                    self._cache.move_to_end(blk)
                inner = pos - blk * CACHE_BLOCK
                take = min(end - pos, len(data) - inner)
                if take <= 0:
                    break
                out += data[inner:inner + take]
                pos += take
        return bytes(out)

    def _read_uncached(self, offset: int, length: int) -> bytes:
        ss = self.sector_size
        a_start = (offset // ss) * ss
        a_end = min(-(-(offset + length) // ss) * ss, -(-self.size // ss) * ss)
        try:
            data = self._raw_read(a_start, a_end - a_start)
        except OSError:
            data = self._read_sector_by_sector(a_start, a_end - a_start)
        skip = offset - a_start
        return data[skip:skip + length]

    def _read_sector_by_sector(self, offset: int, length: int) -> bytes:
        ss = self.sector_size
        out = bytearray()
        for pos in range(offset, offset + length, ss):
            try:
                chunk = self._raw_read(pos, ss)
                if len(chunk) < ss:
                    chunk = chunk + b"\0" * (ss - len(chunk))
            except OSError:
                self.bad_sectors.add(pos // ss)
                chunk = b"\0" * ss
            out += chunk
        return bytes(out)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


class FileSource(BlockSource):
    """Disk image file (.img/.dd/.raw/.bin/.iso, fixed .vhd)."""

    def __init__(self, path: str) -> None:
        super().__init__()
        self.path = path
        self.name = os.path.basename(path)
        self._f = open(path, "rb", buffering=0)
        self.size = os.fstat(self._f.fileno()).st_size
        # A fixed-size VHD is a raw image followed by a 512-byte "conectix" footer.
        if self.size >= 512:
            self._f.seek(self.size - 512)
            if self._f.read(8) == b"conectix":
                self.size -= 512
                self.name += " (VHD)"
        self.sector_size = 512

    def _raw_read(self, offset: int, length: int) -> bytes:
        self._f.seek(offset)
        return self._f.read(length)

    def close(self) -> None:
        self._f.close()


class SubSource(BlockSource):
    """A window (e.g. one partition) onto a parent source."""

    def __init__(self, parent: BlockSource, offset: int, size: int, name: str = "") -> None:
        super().__init__()
        self.parent = parent
        self.offset = offset
        self.size = max(0, min(size, parent.size - offset))
        self.sector_size = parent.sector_size
        self.name = name or f"{parent.name}@{offset}"
        self.bad_sectors = parent.bad_sectors

    def read(self, offset: int, length: int) -> bytes:
        if offset < 0 or offset >= self.size or length <= 0:
            return b""
        length = min(length, self.size - offset)
        return self.parent.read(self.offset + offset, length)


# ---------------------------------------------------------------------------
# Windows raw device access
# ---------------------------------------------------------------------------
if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)

    GENERIC_READ = 0x80000000
    FILE_SHARE_READ = 1
    FILE_SHARE_WRITE = 2
    OPEN_EXISTING = 3
    INVALID_HANDLE_VALUE = wintypes.HANDLE(-1).value
    IOCTL_DISK_GET_LENGTH_INFO = 0x7405C
    IOCTL_DISK_GET_DRIVE_GEOMETRY_EX = 0x700A0

    _k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                                 wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    _k32.CreateFileW.restype = wintypes.HANDLE
    _k32.ReadFile.argtypes = [wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD,
                              ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID]
    _k32.ReadFile.restype = wintypes.BOOL
    _k32.SetFilePointerEx.argtypes = [wintypes.HANDLE, ctypes.c_longlong,
                                      ctypes.POINTER(ctypes.c_longlong), wintypes.DWORD]
    _k32.SetFilePointerEx.restype = wintypes.BOOL
    _k32.DeviceIoControl.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD,
                                     wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
                                     wintypes.LPVOID]
    _k32.DeviceIoControl.restype = wintypes.BOOL
    _k32.CloseHandle.argtypes = [wintypes.HANDLE]

    def open_device_handle(path: str, access: int = GENERIC_READ):
        h = _k32.CreateFileW(path, access, FILE_SHARE_READ | FILE_SHARE_WRITE, None,
                             OPEN_EXISTING, 0, None)
        if h == INVALID_HANDLE_VALUE or h is None:
            raise ctypes.WinError(ctypes.get_last_error())
        return h

    def ioctl(handle, code: int, out_size: int, in_buf: bytes | None = None) -> bytes | None:
        out = ctypes.create_string_buffer(out_size)
        ret = wintypes.DWORD()
        inb = ctypes.create_string_buffer(in_buf, len(in_buf)) if in_buf else None
        ok = _k32.DeviceIoControl(handle, code, inb, len(in_buf) if in_buf else 0,
                                  out, out_size, ctypes.byref(ret), None)
        if not ok:
            return None
        return out.raw[:ret.value]

    def close_handle(h) -> None:
        _k32.CloseHandle(h)

    class DeviceSource(BlockSource):
        """Raw physical disk (\\\\.\\PhysicalDriveN) or volume (\\\\.\\C:). Needs admin rights."""

        def __init__(self, path: str, name: str | None = None) -> None:
            super().__init__()
            import struct
            self.path = path
            self.name = name or path
            self._h = open_device_handle(path)
            geo = ioctl(self._h, IOCTL_DISK_GET_DRIVE_GEOMETRY_EX, 256)
            if geo and len(geo) >= 32:
                self.sector_size = struct.unpack_from("<I", geo, 20)[0] or 512
            length = ioctl(self._h, IOCTL_DISK_GET_LENGTH_INFO, 8)
            if length:
                self.size = struct.unpack("<q", length)[0]
            elif geo:
                self.size = struct.unpack_from("<q", geo, 24)[0]
            else:
                close_handle(self._h)
                raise SourceError(f"Cannot determine size of {path}")
            self._buf_size = 0
            self._buf = None

        def _raw_read(self, offset: int, length: int) -> bytes:
            if length > self._buf_size:
                self._buf = ctypes.create_string_buffer(length)
                self._buf_size = length
            newpos = ctypes.c_longlong()
            if not _k32.SetFilePointerEx(self._h, offset, ctypes.byref(newpos), 0):
                raise ctypes.WinError(ctypes.get_last_error())
            got = wintypes.DWORD()
            if not _k32.ReadFile(self._h, self._buf, length, ctypes.byref(got), None):
                raise ctypes.WinError(ctypes.get_last_error())
            return self._buf.raw[:got.value]

        def close(self) -> None:
            if self._h:
                close_handle(self._h)
                self._h = None


def open_source(path: str) -> BlockSource:
    """Open a device path (\\\\.\\...) or image file read-only."""
    if path.startswith("\\\\.\\"):
        if sys.platform != "win32":
            raise SourceError("Raw device access is only implemented on Windows")
        return DeviceSource(path)
    return FileSource(path)
