"""NTFS parser: walks every MFT record, existing and deleted.

Deleted files are MFT records whose "in use" flag (0x0001) is cleared. Their
$FILE_NAME (name + parent folder) and $DATA run list usually survive until the record
is reused, so we can rebuild the folder tree and read the original clusters.
"""
from __future__ import annotations

import struct
from typing import Iterator

from ..core.model import (FAIR, GOOD, LIVE, POOR, CancelToken, FileEntry, ScanResult,
                          filetime_to_dt)
from ..core.source import BlockSource

ATTR_STANDARD_INFORMATION = 0x10
ATTR_ATTRIBUTE_LIST = 0x20
ATTR_FILE_NAME = 0x30
ATTR_DATA = 0x80
ATTR_END = 0xFFFFFFFF

FLAG_IN_USE = 0x0001
FLAG_DIRECTORY = 0x0002

ROOT_RECORD = 5
FIRST_USER_RECORD = 16  # 0-15 are metadata files ($MFT, $LogFile, ...)


class NTFSError(Exception):
    pass


def decode_runlist(data: bytes, pos: int, end: int) -> list[tuple[int | None, int]]:
    """Decode an NTFS data run list -> [(lcn or None for sparse, cluster_count)]."""
    runs: list[tuple[int | None, int]] = []
    lcn = 0
    while pos < end:
        header = data[pos]
        if header == 0:
            break
        len_size = header & 0x0F
        off_size = header >> 4
        pos += 1
        if len_size == 0 or pos + len_size + off_size > len(data):
            break
        count = int.from_bytes(data[pos:pos + len_size], "little")
        pos += len_size
        if off_size == 0:
            runs.append((None, count))
        else:
            delta = int.from_bytes(data[pos:pos + off_size], "little", signed=True)
            pos += off_size
            lcn += delta
            if lcn < 0:
                break
            runs.append((lcn, count))
    return runs


def apply_fixups(rec: bytearray, stride: int = 512) -> bool:
    """Apply the update-sequence array. Returns False if the record looks torn."""
    usa_off, usa_count = struct.unpack_from("<HH", rec, 4)
    if usa_count < 2 or usa_off + usa_count * 2 > len(rec):
        return False
    usn = rec[usa_off:usa_off + 2]
    ok = True
    for i in range(1, usa_count):
        end = i * stride
        if end > len(rec):
            break
        if rec[end - 2:end] != usn:
            ok = False
        rec[end - 2:end] = rec[usa_off + 2 * i:usa_off + 2 * i + 2]
    return ok


def lznt1_decompress(buf: bytes, out_limit: int) -> bytes:
    """Decompress LZNT1 (NTFS compression)."""
    out = bytearray()
    pos = 0
    n = len(buf)
    while pos + 2 <= n and len(out) < out_limit:
        hdr = struct.unpack_from("<H", buf, pos)[0]
        pos += 2
        if hdr == 0:
            break
        size = (hdr & 0x0FFF) + 1
        chunk_end = min(pos + size, n)
        if not hdr & 0x8000:  # uncompressed chunk
            out += buf[pos:chunk_end]
            pos = chunk_end
            continue
        chunk_start = len(out)
        while pos < chunk_end:
            flags = buf[pos]
            pos += 1
            for bit in range(8):
                if pos >= chunk_end:
                    break
                if not flags & (1 << bit):
                    out.append(buf[pos])
                    pos += 1
                else:
                    if pos + 2 > chunk_end:
                        pos = chunk_end
                        break
                    tok = struct.unpack_from("<H", buf, pos)[0]
                    pos += 2
                    produced = len(out) - chunk_start
                    shift = 12
                    p = produced - 1
                    while p >= 0x10:
                        shift -= 1
                        p >>= 1
                    length = (tok & ((1 << shift) - 1)) + 3
                    back = (tok >> shift) + 1
                    start = len(out) - back
                    if start < 0:
                        return bytes(out)
                    for k in range(length):
                        out.append(out[start + k])
        pos = chunk_end
    return bytes(out[:out_limit])


class NTFSRecord:
    __slots__ = ("num", "seq", "flags", "base", "names", "si", "data_runs", "data_size",
                 "data_resident", "data_flags", "data_init", "comp_unit", "ads", "has_attr_list",
                 "torn")

    def __init__(self) -> None:
        self.names: list[tuple[int, int, int, str, int, int]] = []  # (ns, parent, pseq, name, ctime, mtime)
        self.si: tuple[int, int, int, int] | None = None
        self.data_runs: list[tuple[int, list]] = []  # (start_vcn, runs)
        self.data_size = 0
        self.data_init = 0
        self.data_resident: bytes | None = None
        self.data_flags = 0
        self.comp_unit = 0
        self.ads: list[tuple[str, int]] = []
        self.has_attr_list = False
        self.torn = False


def parse_record(rec: bytearray, num: int) -> NTFSRecord | None:
    """Parse one MFT record (fix-ups applied in place)."""
    if rec[:4] != b"FILE":
        return None
    r = NTFSRecord()
    r.torn = not apply_fixups(rec)
    r.num = num
    r.seq, = struct.unpack_from("<H", rec, 16)
    attr_off, r.flags = struct.unpack_from("<HH", rec, 20)
    used = struct.unpack_from("<I", rec, 24)[0]
    r.base = struct.unpack_from("<Q", rec, 32)[0] & 0xFFFFFFFFFFFF
    end = min(used or len(rec), len(rec))
    pos = attr_off
    while pos + 16 <= end:
        atype, alen = struct.unpack_from("<II", rec, pos)
        if atype == ATTR_END or alen < 16 or pos + alen > len(rec):
            break
        nonres = rec[pos + 8]
        name_len = rec[pos + 9]
        name_off, aflags = struct.unpack_from("<HH", rec, pos + 10)
        aname = rec[pos + name_off:pos + name_off + 2 * name_len].decode("utf-16-le", "replace") \
            if name_len else ""
        if not nonres:
            vlen, voff = struct.unpack_from("<IH", rec, pos + 16)
            value = bytes(rec[pos + voff:pos + voff + vlen])
            if atype == ATTR_STANDARD_INFORMATION and len(value) >= 36:
                c, m, _mc, a = struct.unpack_from("<QQQQ", value, 0)
                r.si = (c, m, a, struct.unpack_from("<I", value, 32)[0])
            elif atype == ATTR_FILE_NAME and len(value) >= 66:
                parent = struct.unpack_from("<Q", value, 0)[0]
                ctime, mtime = struct.unpack_from("<QQ", value, 8)
                nlen, ns = value[64], value[65]
                name = value[66:66 + 2 * nlen].decode("utf-16-le", "replace")
                r.names.append((ns, parent & 0xFFFFFFFFFFFF, parent >> 48, name, ctime, mtime))
            elif atype == ATTR_DATA:
                if aname:
                    r.ads.append((aname, len(value)))
                else:
                    r.data_resident = value
                    r.data_size = r.data_init = len(value)
            elif atype == ATTR_ATTRIBUTE_LIST:
                r.has_attr_list = True
        else:
            start_vcn = struct.unpack_from("<Q", rec, pos + 16)[0]
            run_off, comp = struct.unpack_from("<HH", rec, pos + 32)
            _alloc, real, init = struct.unpack_from("<QQQ", rec, pos + 40)
            if atype == ATTR_DATA:
                if aname:
                    if start_vcn == 0:
                        r.ads.append((aname, real))
                else:
                    runs = decode_runlist(rec, pos + run_off, pos + alen)
                    r.data_runs.append((start_vcn, runs))
                    r.data_flags = aflags
                    if start_vcn == 0:
                        r.data_size, r.data_init = real, init
                        r.comp_unit = comp
            elif atype == ATTR_ATTRIBUTE_LIST:
                r.has_attr_list = True
        pos += alen
    return r


class NTFSVolume:
    def __init__(self, src: BlockSource, geometry: tuple[int, int] | None = None) -> None:
        """Open from the boot sector, or with geometry=(cluster_size, record_size) when the
        boot sector is gone (formatted / overwritten volumes)."""
        self.src = src
        self.bitmap: bytes | None = None
        self.label = ""
        if geometry:
            self.cluster, self.rec_size = geometry
            self.bps, self.spc = 512, self.cluster // 512
            self.total_sectors = src.size // 512
            self.mft_lcn = self.mftmirr_lcn = 0
            self.serial = 0
            return
        boot = src.read(0, 512)
        if boot[3:11] != b"NTFS    ":
            raise NTFSError("Not an NTFS volume")
        self.bps = struct.unpack_from("<H", boot, 11)[0]
        spc = boot[13]
        self.spc = 1 << (256 - spc) if spc > 0x80 else spc
        self.cluster = self.bps * self.spc
        self.total_sectors = struct.unpack_from("<Q", boot, 40)[0]
        self.mft_lcn = struct.unpack_from("<Q", boot, 48)[0]
        self.mftmirr_lcn = struct.unpack_from("<Q", boot, 56)[0]
        cpr = struct.unpack_from("<b", boot, 64)[0]
        self.rec_size = (1 << -cpr) if cpr < 0 else cpr * self.cluster
        self.serial = struct.unpack_from("<Q", boot, 72)[0]
        if not self.cluster or not self.rec_size or self.rec_size > 65536:
            raise NTFSError("Corrupt NTFS boot sector")
        self.bitmap: bytes | None = None
        self.label = ""

    # ------------------------------------------------------------------ records
    def _read_record_at(self, offset: int) -> bytearray | None:
        rec = bytearray(self.src.read(offset, self.rec_size))
        if rec[:4] != b"FILE":
            return None
        return rec

    def parse_record(self, rec: bytearray, num: int) -> NTFSRecord | None:
        return parse_record(rec, num)


    def _mft_extents(self) -> list[tuple[int, int]]:
        """Byte extents (offset, length) of the $MFT itself, from record 0."""
        rec = self._read_record_at(self.mft_lcn * self.cluster)
        if rec is None:
            rec = self._read_record_at(self.mftmirr_lcn * self.cluster)
            if rec is None:
                raise NTFSError("Both $MFT and $MFTMirr are unreadable. Use Deep Scan.")
        r0 = self.parse_record(rec, 0)
        if not r0 or not r0.data_runs:
            raise NTFSError("$MFT record has no data runs")
        extents = []
        for _vcn, runs in sorted(r0.data_runs):
            for lcn, count in runs:
                if lcn is not None:
                    extents.append((lcn * self.cluster, count * self.cluster))
        # Clip to the real $MFT size
        remaining = r0.data_size or sum(l for _o, l in extents)
        clipped = []
        for off, ln in extents:
            if remaining <= 0:
                break
            clipped.append((off, min(ln, remaining)))
            remaining -= ln
        return clipped

    def iter_records(self, progress=None, cancel: CancelToken | None = None) -> Iterator[NTFSRecord]:
        extents = self._mft_extents()
        total_recs = sum(l for _o, l in extents) // self.rec_size
        num = 0
        chunk = max(self.rec_size, (4 << 20) // self.rec_size * self.rec_size)
        for off, length in extents:
            pos = 0
            while pos < length:
                if cancel:
                    cancel.check()
                n = min(chunk, length - pos)
                buf = self.src.read(off + pos, n)
                for i in range(0, len(buf) - self.rec_size + 1, self.rec_size):
                    rec = bytearray(buf[i:i + self.rec_size])
                    r = self.parse_record(rec, num)
                    if r is not None:
                        yield r
                    num += 1
                pos += n
                if progress:
                    progress(num, total_recs, f"Reading MFT records… {num:,}/{total_recs:,}")

    def _load_bitmap(self, records: dict[int, NTFSRecord]) -> None:
        r = records.get(6)  # $Bitmap
        if not r:
            return
        out = bytearray()
        for b in self._iter_runs(r, max(r.data_size, 0)):
            out += b
        self.bitmap = bytes(out)

    def cluster_in_use(self, lcn: int) -> bool:
        if self.bitmap is None:
            return False
        byte = lcn >> 3
        if byte >= len(self.bitmap):
            return False
        return bool(self.bitmap[byte] & (1 << (lcn & 7)))

    # ------------------------------------------------------------------ scan
    def scan(self, title: str, progress=None, cancel: CancelToken | None = None) -> ScanResult:
        records: dict[int, NTFSRecord] = {}
        extensions: list[NTFSRecord] = []
        for r in self.iter_records(progress, cancel):
            if r.base:
                extensions.append(r)
            else:
                records[r.num] = r
        merge_extensions(records, extensions)
        self._load_bitmap(records)
        root = self.build_tree(records)
        res = ScanResult(title, "NTFS", root)
        res.info = {
            "File system": "NTFS",
            "Cluster size": f"{self.cluster:,} bytes",
            "MFT record size": f"{self.rec_size} bytes",
            "Volume serial": f"{self.serial:016X}",
            "MFT records": f"{len(records):,}",
        }
        if records.get(3) is None:
            res.warnings.append("$Volume record missing")
        if self.bitmap is None:
            res.warnings.append("$Bitmap unreadable: recovery confidence is approximate")
        return res

    def load_bitmap_from_mft(self) -> bool:
        """Load $Bitmap (record 6) of the volume described by the boot sector."""
        try:
            extents = self._mft_extents()
        except NTFSError:
            return False
        off = extents[0][0] + 6 * self.rec_size if extents else None
        if off is None or extents[0][1] < 7 * self.rec_size:
            return False
        rec = self._read_record_at(off)
        r = parse_record(rec, 6) if rec else None
        if r is None:
            return False
        self._load_bitmap({6: r})
        return self.bitmap is not None

    def build_tree(self, records: dict[int, "NTFSRecord"], lost: bool = False,
                   skip_system: bool = False) -> FileEntry:
        """Turn parsed MFT records into a folder tree.

        lost=True: records come from a formatted / damaged volume, so every file is
        "lost" whatever its in-use flag says."""
        root = FileEntry("", is_dir=True)
        root.record_id = ROOT_RECORD
        orphans = FileEntry("$Orphans (folder unknown)", is_dir=True, deleted=True)
        orphans.note = "Files whose original folder record was reused or not found"
        entries: dict[int, FileEntry] = {ROOT_RECORD: root}
        parents: dict[int, tuple[int, int]] = {}

        for num, r in records.items():
            if num == ROOT_RECORD or not r.names:
                continue
            ns, parent, pseq, name, ctime, mtime = sorted(r.names, key=lambda n: n[0] == 2)[0]
            if skip_system and num < FIRST_USER_RECORD and name.startswith("$"):
                continue
            is_dir = bool(r.flags & FLAG_DIRECTORY)
            deleted = lost or not (r.flags & FLAG_IN_USE)
            e = FileEntry(name, is_dir=is_dir, size=0 if is_dir else r.data_size, deleted=deleted,
                          provider=self, data=r)
            e.record_id = num
            if r.si:
                e.created, e.modified, e.accessed = (filetime_to_dt(t) for t in r.si[:3])
                e.attrs = r.si[3]
            else:
                e.created, e.modified = filetime_to_dt(ctime), filetime_to_dt(mtime)
            if not is_dir:
                e.confidence = self._confidence(r) if deleted else LIVE
                if r.data_flags & 0x4000:
                    e.note = "EFS-encrypted: content cannot be decrypted"
                elif r.data_flags & 0x0001:
                    e.note = "NTFS-compressed"
                if r.ads:
                    e.note = (e.note + "; " if e.note else "") + \
                        "streams: " + ", ".join(n for n, _s in r.ads[:5])
                if r.torn:
                    e.note = (e.note + "; " if e.note else "") + "record partly damaged"
                if lost and r.flags & FLAG_IN_USE:
                    e.note = (e.note + "; " if e.note else "") + "from a formatted or lost volume"
            entries[num] = e
            parents[num] = (parent, pseq)

        for num, e in entries.items():
            if num == ROOT_RECORD:
                continue
            parent_num, pseq = parents[num]
            p = entries.get(parent_num)
            pr = records.get(parent_num)
            if p is not None and p.is_dir and parent_num != num and \
                    (pr is None or pr.seq == pseq or e.deleted):
                anc, ok, hops = p, True, 0
                while anc is not None and hops < 4096:  # cycle guard
                    if anc is e:
                        ok = False
                        break
                    anc = anc.parent
                    hops += 1
                if ok:
                    p.add(e)
                    continue
            if not e.deleted:
                e.note = (e.note + "; " if e.note else "") + "parent folder not found"
            orphans.add(e)
        if orphans.children:
            root.add(orphans)
        _sort_tree(root)
        return root

    def _confidence(self, r: NTFSRecord) -> str:
        if r.data_resident is not None:
            return GOOD
        if not r.data_runs:
            return POOR if r.data_size else GOOD
        if r.has_attr_list and len(r.data_runs) == 1 and r.data_runs[0][0] == 0:
            covered = sum(c for _l, c in r.data_runs[0][1]) * self.cluster
            if covered < r.data_size:
                return FAIR
        if self.bitmap is None:
            return FAIR
        total = reused = 0
        for _vcn, runs in r.data_runs:
            for lcn, count in runs:
                if lcn is None:
                    continue
                # sample up to 64 clusters per run to keep scans fast
                stepn = max(1, count // 64)
                for c in range(lcn, lcn + count, stepn):
                    total += 1
                    reused += self.cluster_in_use(c)
        if not total:
            return GOOD
        if reused == 0:
            return GOOD
        return POOR if reused / total > 0.1 else FAIR

    # ------------------------------------------------------------------ content
    def _iter_runs(self, r: NTFSRecord, size: int, chunk: int = 1 << 20) -> Iterator[bytes]:
        remaining = size
        for _vcn, runs in r.data_runs:
            for lcn, count in runs:
                if remaining <= 0:
                    return
                length = count * self.cluster
                pos = 0
                while pos < length and remaining > 0:
                    n = min(chunk, length - pos, remaining)
                    if lcn is None:
                        yield b"\0" * n
                    else:
                        yield self.src.read(lcn * self.cluster + pos, n)
                    pos += n
                    remaining -= n
        if remaining > 0:  # run list ended early (extension record lost)
            while remaining > 0:
                n = min(chunk, remaining)
                yield b"\0" * n
                remaining -= n

    def _iter_compressed(self, r: NTFSRecord, size: int) -> Iterator[bytes]:
        unit = (1 << r.comp_unit) if r.comp_unit else 16
        unit_bytes = unit * self.cluster
        flat: list[int | None] = []
        for _vcn, runs in r.data_runs:
            for lcn, count in runs:
                if lcn is None:
                    flat.extend([None] * count)
                else:
                    flat.extend(range(lcn, lcn + count))
        remaining = size
        for u in range(0, len(flat), unit):
            if remaining <= 0:
                break
            group = flat[u:u + unit]
            real = [c for c in group if c is not None]
            if len(real) == len(group):        # stored uncompressed
                data = b"".join(self.src.read(c * self.cluster, self.cluster) for c in real)
            elif not real:                       # sparse
                data = b"\0" * unit_bytes
            else:                                # compressed
                raw = b"".join(self.src.read(c * self.cluster, self.cluster) for c in real)
                data = lznt1_decompress(raw, unit_bytes)
                data += b"\0" * (unit_bytes - len(data))
            data = data[:remaining]
            remaining -= len(data)
            yield data

    def iter_content(self, entry: FileEntry, chunk: int = 1 << 20) -> Iterator[bytes]:
        r: NTFSRecord = entry.data
        if r.data_resident is not None:
            yield r.data_resident
            return
        if r.data_flags & 0x0001:
            yield from self._iter_compressed(r, r.data_size)
            return
        init = r.data_init if 0 < r.data_init <= r.data_size else r.data_size
        yield from self._iter_runs(r, init, chunk)
        tail = r.data_size - init
        while tail > 0:
            n = min(chunk, tail)
            yield b"\0" * n
            tail -= n


def merge_extensions(records: dict[int, NTFSRecord], extensions: list[NTFSRecord]) -> None:
    """Merge $DATA runs stored in extension records into their base records."""
    for ext in extensions:
        base = records.get(ext.base)
        if base is None:
            continue
        for vcn, runs in ext.data_runs:
            if not any(v == vcn for v, _r in base.data_runs):
                base.data_runs.append((vcn, runs))
        if not base.names and ext.names:
            base.names.extend(ext.names)
    for r in records.values():
        r.data_runs.sort(key=lambda x: x[0])


def _sort_tree(root: FileEntry) -> None:
    for e in root.walk():
        if e.children:
            e.children.sort(key=lambda c: (not c.is_dir, c.name.lower()))
