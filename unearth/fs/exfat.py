"""exFAT parser with deleted-file recovery.

exFAT stores each file as an "entry set" (File + Stream Extension + File Name entries).
Deleting a file clears the in-use bit (0x80) of every entry in the set and frees its
clusters in the allocation bitmap, but leaves name, size and first cluster intact."""
from __future__ import annotations

import struct

from ..core.extents import ExtentProvider, Extents, clusters_to_extents
from ..core.model import (FAIR, GOOD, LIVE, POOR, CancelToken, FileEntry, ScanResult, dos_to_dt)
from ..core.source import BlockSource
from .ntfs import _sort_tree


class ExFATError(Exception):
    pass


def _ts(v: int, ms10: int = 0):
    return dos_to_dt(v >> 16, v & 0xFFFF, ms10)


class ExFATVolume(ExtentProvider):
    def __init__(self, src: BlockSource) -> None:
        super().__init__(src)
        b = src.read(0, 512)
        if b[3:11] != b"EXFAT   ":
            raise ExFATError("Not an exFAT volume")
        (self.fat_off, self.fat_len, self.heap_off, self.nclusters, self.root_cluster,
         self.serial) = struct.unpack_from("<IIIIII", b, 80)
        self.bps = 1 << b[108]
        self.cs = self.bps << b[109]
        fat = src.read(self.fat_off * self.bps, min(self.fat_len * self.bps, (self.nclusters + 2) * 4))
        self.fat = fat
        self.bitmap: bytes | None = None
        self.label = ""

    def coff(self, c: int) -> int:
        return self.heap_off * self.bps + (c - 2) * self.cs

    def valid(self, c: int) -> bool:
        return 2 <= c < self.nclusters + 2

    def next_cluster(self, c: int) -> int:
        off = c * 4
        if off + 4 > len(self.fat):
            return 0xFFFFFFFF
        return struct.unpack_from("<I", self.fat, off)[0]

    def chain(self, start: int, nclusters: int) -> list[int]:
        out, seen, c = [], set(), start
        while self.valid(c) and c not in seen and len(out) < nclusters:
            seen.add(c)
            out.append(c)
            c = self.next_cluster(c)
        return out

    def allocated(self, c: int) -> bool:
        if self.bitmap is None:
            return False
        i = c - 2
        return bool(self.bitmap[i >> 3] & (1 << (i & 7))) if 0 <= i >> 3 < len(self.bitmap) else False

    def clusters_for(self, first: int, length: int, no_fat_chain: bool, deleted: bool):
        need = max(1, -(-length // self.cs)) if length else 0
        if not need or not self.valid(first):
            return [], (GOOD if not need else POOR)
        contiguous = [c for c in range(first, first + need) if self.valid(c)]
        if no_fat_chain:
            clusters = contiguous
        else:
            clusters = self.chain(first, need)
            if len(clusters) < need:
                clusters = contiguous  # FAT chain cleared on delete -> assume contiguous
                if deleted:
                    return clusters, self._conf(clusters, FAIR)
        if not deleted:
            return clusters, LIVE
        return clusters, self._conf(clusters, GOOD)

    def _conf(self, clusters: list[int], best: str) -> str:
        if self.bitmap is None:
            return FAIR
        reused = sum(1 for c in clusters[:: max(1, len(clusters) // 64)] if self.allocated(c))
        return best if reused == 0 else POOR

    def _read_dir(self, first: int, length: int | None, no_fat_chain: bool) -> bytes:
        if length is None:  # root: FAT chain, unknown length
            clusters = self.chain(first, 1 << 16)
        else:
            clusters, _ = self.clusters_for(first, length, no_fat_chain, False)
        return b"".join(self.src.read(self.coff(c), self.cs) for c in clusters)

    def _entry_sets(self, data: bytes):
        i = 0
        n = len(data)
        while i + 32 <= n:
            t = data[i]
            if t == 0x00:
                break
            in_use = bool(t & 0x80)
            code = t & 0x7F
            if t == 0x83:
                cnt = data[i + 1]
                self.label = data[i + 2:i + 2 + cnt * 2].decode("utf-16-le", "replace")
            elif t == 0x81 and self.bitmap is None:
                first, length = struct.unpack_from("<IQ", data, i + 20)
                bm = self.chain(first, -(-length // self.cs))
                self.bitmap = b"".join(self.src.read(self.coff(c), self.cs) for c in bm)[:length]
            if code == 0x05:  # File entry (0x85 in use, 0x05 deleted)
                sec = data[i + 1]
                if 2 <= sec <= 18 and i + 32 * (sec + 1) <= n:
                    s = data[i + 32:i + 64]
                    if (s[0] & 0x7F) == 0x40:
                        yield in_use, data[i:i + 32 * (sec + 1)]
                        i += 32 * (sec + 1)
                        continue
            i += 32

    def _parse_set(self, es: bytes):
        attrs = struct.unpack_from("<H", es, 4)[0]
        ctime, mtime, atime = struct.unpack_from("<III", es, 8)
        c10, m10 = es[20], es[21]
        s = es[32:64]
        flags = s[1]
        name_len = s[3]
        valid_len, = struct.unpack_from("<Q", s, 8)
        first, = struct.unpack_from("<I", s, 20)
        length, = struct.unpack_from("<Q", s, 24)
        name = ""
        for k in range(2, len(es) // 32):
            ne = es[32 * k:32 * k + 32]
            if (ne[0] & 0x7F) != 0x41:
                break
            name += ne[2:32].decode("utf-16-le", "replace")
        name = name[:name_len]
        return {
            "name": name or "(no name)", "attrs": attrs, "is_dir": bool(attrs & 0x10),
            "created": _ts(ctime, c10), "modified": _ts(mtime, m10), "accessed": _ts(atime),
            "no_fat_chain": bool(flags & 0x02), "first": first, "length": length, "valid": valid_len,
        }

    def scan(self, title: str, progress=None, cancel: CancelToken | None = None) -> ScanResult:
        root = FileEntry("", is_dir=True)
        # Root first, so the allocation bitmap is known before judging deleted files
        stack: list[tuple[FileEntry, bytes, bool]] = \
            [(root, self._read_dir(self.root_cluster, None, False), False)]
        visited = {self.root_cluster}
        count = 0
        while stack:
            if cancel:
                cancel.check()
            parent, data, parent_deleted = stack.pop()
            for in_use, es in list(self._entry_sets(data)):
                d = self._parse_set(es)
                deleted = (not in_use) or parent_deleted
                e = FileEntry(d["name"], is_dir=d["is_dir"], size=0 if d["is_dir"] else d["length"],
                              deleted=deleted, provider=self)
                e.created, e.modified, e.accessed = d["created"], d["modified"], d["accessed"]
                e.attrs = d["attrs"]
                e.record_id = d["first"]
                clusters, conf = self.clusters_for(d["first"], d["length"], d["no_fat_chain"], deleted)
                if d["is_dir"]:
                    if d["first"] not in visited and self.valid(d["first"]):
                        visited.add(d["first"])
                        sub = b"".join(self.src.read(self.coff(c), self.cs) for c in clusters)
                        stack.append((e, sub, deleted))
                else:
                    e.confidence = conf
                    e.data = Extents(clusters_to_extents(clusters, self.coff, self.cs), d["length"])
                    if d["valid"] < d["length"]:
                        e.note = f"only first {d['valid']:,} bytes were written"
                parent.add(e)
                count += 1
            if progress:
                progress(count, 0, f"Reading folders… {count:,} entries")
        _sort_tree(root)
        res = ScanResult(title, "exFAT", root)
        res.info = {
            "File system": "exFAT",
            "Volume label": self.label,
            "Cluster size": f"{self.cs:,} bytes",
            "Clusters": f"{self.nclusters:,}",
            "Serial": f"{self.serial >> 16:04X}-{self.serial & 0xFFFF:04X}",
        }
        if self.bitmap is None:
            res.warnings.append("Allocation bitmap not found: confidence values are approximate")
        return res
