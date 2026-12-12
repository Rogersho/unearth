"""Generic content provider for files stored as a list of byte extents."""
from __future__ import annotations

from typing import Iterator

from .model import FileEntry
from .source import BlockSource


class Extents:
    __slots__ = ("extents", "size")

    def __init__(self, extents: list[tuple[int, int]], size: int) -> None:
        self.extents = extents  # [(offset, length)] on the source
        self.size = size


def clusters_to_extents(clusters: list[int], offset_of, cluster_size: int) -> list[tuple[int, int]]:
    """Merge a cluster list into contiguous byte extents."""
    out: list[tuple[int, int]] = []
    for c in clusters:
        off = offset_of(c)
        if out and out[-1][0] + out[-1][1] == off:
            out[-1] = (out[-1][0], out[-1][1] + cluster_size)
        else:
            out.append((off, cluster_size))
    return out


class ExtentProvider:
    def __init__(self, src: BlockSource) -> None:
        self.src = src

    def iter_content(self, entry: FileEntry, chunk: int = 1 << 20) -> Iterator[bytes]:
        ext: Extents = entry.data
        remaining = ext.size
        for off, length in ext.extents:
            pos = 0
            while pos < length and remaining > 0:
                n = min(chunk, length - pos, remaining)
                data = self.src.read(off + pos, n)
                if len(data) < n:
                    data += b"\0" * (n - len(data))
                yield data
                pos += n
                remaining -= n
            if remaining <= 0:
                return
