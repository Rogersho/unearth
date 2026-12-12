"""Shared data model for scan results."""
from __future__ import annotations

import datetime as _dt
from typing import Iterator, Protocol

EPOCH_1601 = _dt.datetime(1601, 1, 1, tzinfo=_dt.timezone.utc)


def filetime_to_dt(ft: int) -> _dt.datetime | None:
    """Windows FILETIME (100 ns since 1601) -> aware datetime."""
    if not ft or ft < 0 or ft > 0x7FFF_FFFF_FFFF_FFFF:
        return None
    try:
        return EPOCH_1601 + _dt.timedelta(microseconds=ft // 10)
    except OverflowError:
        return None


def dos_to_dt(date: int, time: int = 0, tenths: int = 0) -> _dt.datetime | None:
    """FAT/exFAT date+time -> naive local datetime."""
    if not date:
        return None
    try:
        return _dt.datetime(1980 + (date >> 9), (date >> 5) & 0xF, date & 0x1F,
                            time >> 11, (time >> 5) & 0x3F, (time & 0x1F) * 2) + \
            _dt.timedelta(milliseconds=tenths * 10)
    except ValueError:
        return None


def human_size(n: int | None) -> str:
    if n is None:
        return ""
    f = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB", "PB"):
        if f < 1024 or unit == "PB":
            return f"{int(f)} {unit}" if unit == "B" else f"{f:.2f} {unit}"
        f /= 1024
    return str(n)


class ContentProvider(Protocol):
    def iter_content(self, entry: "FileEntry", chunk: int = 1 << 20) -> Iterator[bytes]: ...


# Confidence levels for deleted files
GOOD = "Good"
FAIR = "Fair"        # data location partly guessed
POOR = "Poor"        # some clusters reused by other files
UNKNOWN = "Unknown"
LIVE = "Existing"


class FileEntry:
    """One file or folder found by a scan (file system parse or carving)."""

    __slots__ = ("name", "is_dir", "size", "deleted", "created", "modified", "accessed",
                 "parent", "children", "provider", "data", "confidence", "ext_type",
                 "record_id", "attrs", "note", "_path")

    def __init__(self, name: str, is_dir: bool = False, size: int = 0, deleted: bool = False,
                 provider: ContentProvider | None = None, data=None) -> None:
        self.name = name
        self.is_dir = is_dir
        self.size = size
        self.deleted = deleted
        self.created = self.modified = self.accessed = None
        self.parent: FileEntry | None = None
        self.children: list[FileEntry] | None = [] if is_dir else None
        self.provider = provider
        self.data = data          # provider-specific location info
        self.confidence = UNKNOWN if deleted else LIVE
        self.ext_type = ""
        self.record_id = None
        self.attrs = 0
        self.note = ""
        self._path: str | None = None

    def add(self, child: "FileEntry") -> None:
        child.parent = self
        child._path = None
        assert self.children is not None
        self.children.append(child)

    @property
    def path(self) -> str:
        if self._path is None:
            parts = []
            node: FileEntry | None = self
            while node is not None and node.parent is not None:
                parts.append(node.name)
                node = node.parent
            self._path = "/" + "/".join(reversed(parts))
        return self._path

    @property
    def extension(self) -> str:
        if self.is_dir or "." not in self.name:
            return ""
        return self.name.rsplit(".", 1)[1].lower()

    def walk(self) -> Iterator["FileEntry"]:
        stack = [self]
        while stack:
            node = stack.pop()
            yield node
            if node.children:
                stack.extend(reversed(node.children))

    def has_deleted(self) -> bool:
        return any(e.deleted for e in self.walk())

    def iter_content(self, chunk: int = 1 << 20) -> Iterator[bytes]:
        if self.provider is None or self.is_dir:
            return iter(())
        return self.provider.iter_content(self, chunk)

    def read_head(self, n: int = 1 << 20) -> bytes:
        out = bytearray()
        for block in self.iter_content(min(n, 1 << 20)):
            out += block
            if len(out) >= n:
                break
        return bytes(out[:n])

    def __repr__(self) -> str:
        return f"<FileEntry {self.path!r} size={self.size} deleted={self.deleted}>"


class ScanResult:
    """The result of scanning one volume or of carving one source."""

    def __init__(self, title: str, fs_type: str, root: FileEntry) -> None:
        self.title = title
        self.fs_type = fs_type
        self.root = root
        self.info: dict[str, str] = {}
        self.warnings: list[str] = []

    def stats(self) -> dict[str, int]:
        files = deleted = dirs = 0
        for e in self.root.walk():
            if e is self.root:
                continue
            if e.is_dir:
                dirs += 1
            else:
                files += 1
                deleted += e.deleted
        return {"files": files, "deleted_files": deleted, "folders": dirs}


class CancelToken:
    def __init__(self) -> None:
        self.cancelled = False

    def cancel(self) -> None:
        self.cancelled = True

    def check(self) -> None:
        if self.cancelled:
            raise ScanCancelled()


class ScanCancelled(Exception):
    pass


Progress = "callable(done:int, total:int, message:str) -> None"
