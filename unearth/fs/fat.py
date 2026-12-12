"""FAT12 / FAT16 / FAT32 parser with deleted-file recovery.

A deleted FAT file keeps its directory entry with the first byte replaced by 0xE5.
Its FAT chain is zeroed, so we keep the start cluster and size, then take the next
free clusters (skipping clusters that now belong to other files)."""
from __future__ import annotations

import struct

from ..core.extents import ExtentProvider, Extents, clusters_to_extents
from ..core.model import (FAIR, GOOD, LIVE, POOR, CancelToken, FileEntry, ScanResult, dos_to_dt)
from ..core.source import BlockSource
from .ntfs import _sort_tree

ATTR_RO, ATTR_HIDDEN, ATTR_SYSTEM, ATTR_VOLUME, ATTR_DIR, ATTR_ARCHIVE = 1, 2, 4, 8, 16, 32
ATTR_LFN = 0x0F
MAX_DIR_CLUSTERS = 65536


class FATError(Exception):
    pass


def lfn_checksum(short: bytes) -> int:
    s = 0
    for b in short[:11]:
        s = (((s & 1) << 7) + (s >> 1) + b) & 0xFF
    return s


def _short_name(raw: bytes, deleted: bool) -> str:
    base = raw[:8].rstrip(b" ")
    ext = raw[8:11].rstrip(b" ")
    if deleted:
        base = b"_" + base[1:]
    elif base[:1] == b"\x05":
        base = b"\xe5" + base[1:]
    name = base.decode("cp437", "replace")
    if ext:
        name += "." + ext.decode("cp437", "replace")
    return name


class FATVolume(ExtentProvider):
    def __init__(self, src: BlockSource) -> None:
        super().__init__(src)
        b = src.read(0, 512)
        if len(b) < 512:
            raise FATError("Volume too small")
        (self.bps, self.spc, self.reserved, self.nfats, self.root_ents, t16, _media, fat16) = \
            struct.unpack_from("<HBHBHHBH", b, 11)
        t32 = struct.unpack_from("<I", b, 32)[0]
        if self.bps not in (512, 1024, 2048, 4096) or not self.spc or not self.nfats:
            raise FATError("Invalid FAT boot sector")
        self.fatsz = fat16 or struct.unpack_from("<I", b, 36)[0]
        self.total = t16 or t32
        root_secs = (self.root_ents * 32 + self.bps - 1) // self.bps
        self.root_off = (self.reserved + self.nfats * self.fatsz) * self.bps
        self.root_size = root_secs * self.bps
        self.data_sec = self.reserved + self.nfats * self.fatsz + root_secs
        self.nclusters = (self.total - self.data_sec) // self.spc
        self.cs = self.bps * self.spc
        if self.nclusters < 4085:
            self.kind, self.eoc = "FAT12", 0xFF8
        elif self.nclusters < 65525:
            self.kind, self.eoc = "FAT16", 0xFFF8
        else:
            self.kind, self.eoc = "FAT32", 0x0FFFFFF8
        self.root_cluster = struct.unpack_from("<I", b, 44)[0] if self.kind == "FAT32" else 0
        label_off = 71 if self.kind == "FAT32" else 43
        self.boot_label = b[label_off:label_off + 11].decode("cp437", "replace").strip()
        self.serial = struct.unpack_from("<I", b, label_off - 4)[0]
        self.fat = self._read_fat()
        self.label = ""

    # ------------------------------------------------------------- FAT table
    def _read_fat(self) -> bytes:
        fat_off = self.reserved * self.bps
        n = self.fatsz * self.bps
        fat = self.src.read(fat_off, n)
        if not fat.strip(b"\0") and self.nfats > 1:  # first copy wiped: try the second
            fat = self.src.read(fat_off + n, n)
        return fat

    def next_cluster(self, c: int) -> int:
        fat = self.fat
        if self.kind == "FAT12":
            off = c + c // 2
            if off + 2 > len(fat):
                return self.eoc
            v = struct.unpack_from("<H", fat, off)[0]
            return v >> 4 if c & 1 else v & 0xFFF
        if self.kind == "FAT16":
            off = c * 2
            return struct.unpack_from("<H", fat, off)[0] if off + 2 <= len(fat) else self.eoc
        off = c * 4
        return struct.unpack_from("<I", fat, off)[0] & 0x0FFFFFFF if off + 4 <= len(fat) else self.eoc

    def is_free(self, c: int) -> bool:
        return self.next_cluster(c) == 0

    def valid_cluster(self, c: int) -> bool:
        return 2 <= c < self.nclusters + 2

    def chain(self, start: int, limit: int | None = None) -> list[int]:
        out = []
        seen = set()
        c = start
        limit = limit or self.nclusters
        while self.valid_cluster(c) and c not in seen and len(out) < limit:
            seen.add(c)
            out.append(c)
            c = self.next_cluster(c)
            if c >= self.eoc or c in (0, 1) or c == self.eoc - 1:  # end / free / bad
                break
        return out

    def guess_deleted_chain(self, start: int, size: int) -> tuple[list[int], str]:
        need = max(1, -(-size // self.cs))
        if not self.valid_cluster(start):
            return [], POOR
        out = []
        c = start
        skipped = False
        start_reused = not self.is_free(start)
        while len(out) < need and self.valid_cluster(c):
            if c == start or self.is_free(c):
                out.append(c)
            else:
                skipped = True
            c += 1
        if start_reused:
            # start cluster belongs to another file now: data is probably overwritten
            return [start + i for i in range(need) if self.valid_cluster(start + i)], POOR
        return out, (FAIR if skipped else GOOD)

    def coff(self, c: int) -> int:
        return (self.data_sec + (c - 2) * self.spc) * self.bps

    # ------------------------------------------------------------- directories
    def _dir_bytes(self, cluster: int, deleted: bool) -> bytes:
        if cluster == 0 and self.kind != "FAT32":
            return self.src.read(self.root_off, self.root_size)
        if not deleted:
            clusters = self.chain(cluster, MAX_DIR_CLUSTERS)
        else:
            clusters = [cluster]
            c = cluster + 1
            while len(clusters) < 256 and self.valid_cluster(c) and self.is_free(c):
                head = self.src.read(self.coff(c), 32)
                if not head or head[0] == 0 or not _plausible_entry(head):
                    break
                clusters.append(c)
                c += 1
        return b"".join(self.src.read(self.coff(c), self.cs) for c in clusters)

    def _parse_dir(self, data: bytes):
        lfn: list[tuple[int, int, str]] = []
        for i in range(0, len(data) - 31, 32):
            e = data[i:i + 32]
            first = e[0]
            if first == 0x00:
                break
            attr = e[11]
            deleted = first == 0xE5
            if attr == ATTR_LFN:
                chars = e[1:11] + e[14:26] + e[28:32]
                part = chars.decode("utf-16-le", "replace").split("\0")[0].replace("￿", "")
                lfn.append((e[0] & 0x3F, e[13], part))
                continue
            if attr & ATTR_VOLUME:
                if not deleted and i < 32 * 64:
                    self.label = e[:11].decode("cp437", "replace").strip()
                lfn = []
                continue
            short = e[:11]
            if short[:2] in (b". ", b"..") or not _plausible_entry(e):
                lfn = []
                continue
            name = ""
            if lfn:
                checks = {c for _s, c, _p in lfn}
                if len(checks) == 1:
                    ck = checks.pop()
                    if deleted or ck == lfn_checksum(short):
                        name = "".join(p for _s, _c, p in reversed(lfn))
            lfn = []
            if not name:
                name = _short_name(short, deleted)
            ctenth, ctime, cdate, adate, hi, wtime, wdate, lo, size = \
                struct.unpack_from("<BHHHHHHHI", e, 13)
            cluster = (hi << 16 | lo) if self.kind == "FAT32" else lo
            yield {
                "name": name, "attr": attr, "deleted": deleted, "cluster": cluster, "size": size,
                "created": dos_to_dt(cdate, ctime, ctenth), "modified": dos_to_dt(wdate, wtime),
                "accessed": dos_to_dt(adate),
            }

    # ------------------------------------------------------------- scan
    def scan(self, title: str, progress=None, cancel: CancelToken | None = None) -> ScanResult:
        root = FileEntry("", is_dir=True)
        visited: set[int] = set()
        count = 0
        stack: list[tuple[FileEntry, int, bool]] = [(root, self.root_cluster, False)]
        while stack:
            if cancel:
                cancel.check()
            parent, cluster, parent_deleted = stack.pop()
            if cluster:
                if cluster in visited:
                    continue
                visited.add(cluster)
            data = self._dir_bytes(cluster, parent_deleted)
            for d in self._parse_dir(data):
                is_dir = bool(d["attr"] & ATTR_DIR)
                deleted = d["deleted"] or parent_deleted
                e = FileEntry(d["name"], is_dir=is_dir, size=0 if is_dir else d["size"],
                              deleted=deleted, provider=self)
                e.created, e.modified, e.accessed = d["created"], d["modified"], d["accessed"]
                e.attrs = d["attr"]
                e.record_id = d["cluster"]
                c = d["cluster"]
                if is_dir:
                    if self.valid_cluster(c) and c not in visited:
                        stack.append((e, c, deleted))
                else:
                    if not d["deleted"] and not parent_deleted:
                        clusters = self.chain(c, -(-d["size"] // self.cs)) if d["size"] else []
                        e.confidence = LIVE
                    elif d["size"] == 0:
                        clusters, e.confidence = [], GOOD
                    else:
                        clusters, e.confidence = self.guess_deleted_chain(c, d["size"])
                    e.data = Extents(clusters_to_extents(clusters, self.coff, self.cs), d["size"])
                parent.add(e)
                count += 1
            if progress:
                progress(count, 0, f"Reading folders… {count:,} entries")
        _sort_tree(root)
        res = ScanResult(title, self.kind, root)
        res.info = {
            "File system": self.kind,
            "Volume label": self.label or self.boot_label,
            "Cluster size": f"{self.cs:,} bytes",
            "Clusters": f"{self.nclusters:,}",
            "Serial": f"{self.serial >> 16:04X}-{self.serial & 0xFFFF:04X}",
        }
        return res


def _plausible_entry(e: bytes) -> bool:
    attr = e[11]
    if attr == ATTR_LFN:
        return True
    if attr & 0xC0:
        return False
    for b in e[1:11]:
        if b < 0x20 or b in b'"*+,/:;<=>?[\\]|':
            return False
    return True
