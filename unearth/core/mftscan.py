"""Rebuild NTFS files from leftover MFT records ("formatted drive recovery").

A quick format writes a new, small MFT and a new boot sector, but most old MFT records
(each one holds a file's name, parent folder, times and data-run list) stay on disk.
This module finds them anywhere on a source, works out where their old volume started
and its cluster size, and rebuilds the old folder tree so files come back *with names*.

Geometry (volume start + cluster size) comes from, in order of trust:
  1. NTFS boot sectors found during the same pass (current or older volumes);
  2. leftover $MFT / $MFTMirr records (records 0 and 1), cross-checked against each other;
  3. a fallback guess (start of source, 4 KiB clusters), flagged as a guess.
"""
from __future__ import annotations

import re
import struct
from collections import Counter, defaultdict
from dataclasses import dataclass, field

from ..fs.ntfs import NTFSError, NTFSRecord, NTFSVolume, merge_extensions, parse_record
from .model import CancelToken, FileEntry, human_size
from .source import BlockSource, SubSource

CLUSTER_SIZES = [512 << i for i in range(8)]  # 512 B .. 64 KiB
_FILE = re.compile(b"FILE")
_NTFS_OEM = re.compile(b"NTFS    ")


@dataclass
class Hit:
    offset: int
    rec_size: int
    num: int | None
    record: NTFSRecord


@dataclass
class Geometry:
    start: int
    cluster: int
    rec_size: int
    size: int | None          # bytes, if known from a boot sector
    source: str               # how it was determined
    hits: list[Hit] = field(default_factory=list)

    def contains(self, off: int) -> bool:
        return off >= self.start and (self.size is None or off < self.start + self.size)


def _record_header_ok(buf: bytes, i: int) -> int:
    """Return the record size if buf[i:] looks like a real MFT record header, else 0."""
    if i + 48 > len(buf):
        return 0
    usa_off, usa_cnt = struct.unpack_from("<HH", buf, i + 4)
    if usa_cnt not in (3, 9) or usa_off not in (0x28, 0x2A, 0x30):
        return 0
    rs = (usa_cnt - 1) * 512
    attr_off, flags = struct.unpack_from("<HH", buf, i + 20)
    used, alloc = struct.unpack_from("<II", buf, i + 24)
    if alloc != rs or not 0 < used <= rs or flags & ~0x000F:
        return 0
    if not usa_off + 2 * usa_cnt <= attr_off < used:
        return 0
    return rs


class MFTScanner:
    """Feed it every chunk of a source (see carver.carve(hook=...)), then call build()."""

    def __init__(self, src: BlockSource) -> None:
        self.src = src
        self.hits: list[Hit] = []
        self.boots: list[tuple[int, bytes]] = []
        self._seen: set[int] = set()

    # ------------------------------------------------------------------ pass
    def feed(self, pos: int, data: bytes, limit: int) -> None:
        for m in _FILE.finditer(data):
            i = m.start()
            if i >= limit:
                break
            off = pos + i
            if off % 512 or off in self._seen:
                continue
            rs = _record_header_ok(data, i)
            if not rs:
                continue
            raw = data[i:i + rs] if i + rs <= len(data) else self.src.read(off, rs)
            if len(raw) < rs:
                continue
            rec = bytearray(raw)
            num = struct.unpack_from("<I", rec, 44)[0] if struct.unpack_from("<H", rec, 4)[0] == 0x30 else None
            try:
                r = parse_record(rec, num if num is not None else -1)
            except (struct.error, IndexError, ValueError):
                continue
            if r is None or (not r.names and not r.base and num not in (0, 1)):
                continue
            self._seen.add(off)
            self.hits.append(Hit(off, rs, num, r))
        for m in _NTFS_OEM.finditer(data):
            i = m.start() - 3
            if i < 0 or i >= limit or (pos + i) % 512:
                continue
            sec = data[i:i + 512]
            if len(sec) == 512 and sec[510:512] == b"\x55\xaa":
                self.boots.append((pos + i, sec))

    # ------------------------------------------------------------------ geometry
    def _geometries(self) -> list[Geometry]:
        hit_offsets = {h.offset for h in self.hits}
        geos: dict[tuple[int, int], Geometry] = {}
        for off, sec in self.boots:
            bps = struct.unpack_from("<H", sec, 11)[0]
            spc = sec[13]
            spc = 1 << (256 - spc) if spc > 0x80 else spc
            cs = bps * spc
            total, mft_lcn, mirr_lcn = struct.unpack_from("<QQQ", sec, 40)
            cpr = struct.unpack_from("<b", sec, 64)[0]
            rs = (1 << -cpr) if cpr < 0 else cpr * cs
            if bps not in (512, 1024, 2048, 4096) or cs not in CLUSTER_SIZES or rs not in (1024, 4096):
                continue
            size = total * bps
            # A boot sector is either the volume's first sector or its backup in the last
            # sector. Whichever start makes the MFT / MFTMirr locations hold real records wins.
            chosen, how = None, ""
            for start in (off, off - size):
                if start >= 0 and (start + mft_lcn * cs in hit_offsets or start + mirr_lcn * cs in hit_offsets):
                    chosen, how = start, "boot sector"
                    break
            if chosen is None:
                chosen, how = off, "boot sector (MFT not found there)"
            geos.setdefault((chosen, cs), Geometry(chosen, cs, rs, size + bps, how))
        # Leftover $MFT records (record 0): their first data run points at themselves.
        recs01 = defaultdict(list)
        for h in self.hits:
            if h.num in (0, 1) and h.record.data_runs:
                recs01[h.num].append(h)
        for h0 in recs01.get(0, []):
            lcn0 = next((l for l, _c in h0.record.data_runs[0][1] if l is not None), None)
            if lcn0 is None:
                continue
            for cs in CLUSTER_SIZES:
                start = h0.offset - lcn0 * cs
                if start < 0 or start % 512:
                    continue
                if (start, cs) in geos:
                    break
                # cross-check: $MFTMirr's run must point at a copy of record 0
                ok = False
                for h1 in recs01.get(1, []):
                    l1 = next((l for l, _c in h1.record.data_runs[0][1] if l is not None), None)
                    if l1 is not None and start + l1 * cs in hit_offsets:
                        ok = True
                        break
                if ok:
                    geos.setdefault((start, cs), Geometry(start, cs, h0.rec_size, None, "old $MFT record"))
                    break
        return sorted(geos.values(), key=lambda g: g.start)

    # ------------------------------------------------------------------ build
    def build(self, progress=None, cancel: CancelToken | None = None) -> list[tuple[FileEntry, Geometry]]:
        if not self.hits:
            return []
        geos = self._geometries()
        fallback = None
        for h in self.hits:
            owner = None
            for g in geos:  # latest-starting volume that contains the record
                if g.contains(h.offset):
                    owner = g
            if owner is None:
                if fallback is None:
                    rs = Counter(x.rec_size for x in self.hits).most_common(1)[0][0]
                    fallback = Geometry(0, 4096, rs, None, "guessed (no boot sector found)")
                owner = fallback
            owner.hits.append(h)
        if fallback:
            geos.append(fallback)

        out = []
        for g in geos:
            if cancel:
                cancel.check()
            built = self._build_volume(g)
            if built is not None:
                out.append((built, g))
        return out

    def _build_volume(self, g: Geometry) -> FileEntry | None:
        hits = g.hits
        if not hits:
            return None
        sub = SubSource(self.src, g.start, (g.size or self.src.size - g.start), f"lost NTFS @ {g.start}")
        vol = NTFSVolume(sub, (g.cluster, g.rec_size))

        # Skip records that belong to the volume's *current* MFT: Quick scan covers them.
        live_extents: list[tuple[int, int]] = []
        try:
            cur = NTFSVolume(sub)
            if cur.cluster == g.cluster:
                live_extents = [(g.start + o, l) for o, l in cur._mft_extents()]
                if cur.load_bitmap_from_mft():
                    vol.bitmap = cur.bitmap
        except (NTFSError, struct.error, IndexError, ValueError):
            pass

        def in_live_mft(off: int) -> bool:
            return any(o <= off < o + l for o, l in live_extents)

        # Records keep their MFT number in the header; where two records claim the same
        # number, trust the one lying in the most common MFT "base" (offset - num*size).
        numbered = [h for h in hits if h.num is not None and not in_live_mft(h.offset)]
        if not numbered:
            return None
        bases = Counter(h.offset - h.num * h.rec_size for h in numbered)
        best: dict[int, Hit] = {}
        for h in numbered:
            cur_h = best.get(h.num)
            if cur_h is None or bases[h.offset - h.num * h.rec_size] > bases[cur_h.offset - cur_h.num * cur_h.rec_size]:
                best[h.num] = h
        records: dict[int, NTFSRecord] = {}
        extensions: list[NTFSRecord] = []
        for num, h in best.items():
            h.record.num = num
            if h.record.base:
                extensions.append(h.record)
            else:
                records[num] = h.record
        merge_extensions(records, extensions)
        if not any(r.names and r.num >= 16 for r in records.values()):
            return None
        tree = vol.build_tree(records, lost=True, skip_system=True)
        n_files = sum(1 for e in tree.walk() if not e.is_dir)
        if not n_files:
            return None
        tree.name = f"Lost NTFS files (volume at {human_size(g.start)})" if g.start else "Lost NTFS files"
        tree.is_dir = True
        tree.deleted = True
        tree.note = f"Rebuilt from {len(records):,} leftover MFT records; geometry from {g.source}"
        return tree


def data_start_offsets(root: FileEntry, g: Geometry) -> set[int]:
    """Absolute source offsets where rebuilt files' data begins (to de-duplicate carving)."""
    out = set()
    for e in root.walk():
        r = e.data if isinstance(e.data, NTFSRecord) else None
        if r is None or e.is_dir or not r.data_runs:
            continue
        first = next((l for l, _c in r.data_runs[0][1] if l is not None), None)
        if first is not None:
            out.add(g.start + first * g.cluster)
    return out
