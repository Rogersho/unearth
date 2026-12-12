"""Partition tables (MBR, GPT), file system detection and lost-partition search."""
from __future__ import annotations

import struct
import uuid
import zlib
from dataclasses import dataclass

from .model import CancelToken
from .source import BlockSource, SubSource

MBR_TYPES = {
    0x01: "FAT12", 0x04: "FAT16 <32M", 0x05: "Extended", 0x06: "FAT16", 0x07: "NTFS/exFAT/HPFS",
    0x0B: "FAT32 (CHS)", 0x0C: "FAT32 (LBA)", 0x0E: "FAT16 (LBA)", 0x0F: "Extended (LBA)",
    0x11: "Hidden FAT12", 0x12: "Recovery/diagnostic", 0x17: "Hidden NTFS", 0x1B: "Hidden FAT32",
    0x1C: "Hidden FAT32 (LBA)", 0x27: "Windows RE", 0x42: "Dynamic disk", 0x82: "Linux swap",
    0x83: "Linux", 0x85: "Linux extended", 0x8E: "Linux LVM", 0xA5: "FreeBSD", 0xA8: "macOS UFS",
    0xAF: "macOS HFS+", 0xEE: "GPT protective", 0xEF: "EFI System", 0xFD: "Linux RAID",
}
EXTENDED_TYPES = {0x05, 0x0F, 0x85}

GPT_TYPES = {
    "c12a7328-f81f-11d2-ba4b-00a0c93ec93b": "EFI System",
    "e3c9e316-0b5c-4db8-817d-f92df00215ae": "Microsoft Reserved",
    "ebd0a0a2-b9e5-4433-87c0-68b6b72699c7": "Basic data",
    "de94bba4-06d1-4d40-a16a-bfd50179d6ac": "Windows Recovery",
    "5808c8aa-7e8f-42e0-85d2-e1e90434cfb3": "LDM metadata",
    "af9b60a0-1431-4f62-bc68-3311714a69ad": "LDM data",
    "e75caf8f-f680-4cee-afa3-b001e56efc2d": "Storage Spaces",
    "0fc63daf-8483-4772-8e79-3d69d8477de4": "Linux filesystem",
    "0657fd6d-a4ab-43c4-84e5-0933c84b4f4f": "Linux swap",
    "e6d6d379-f507-44c2-a23c-238f2a3df928": "Linux LVM",
    "a19d880f-05fc-4d3b-a006-743f0f84911e": "Linux RAID",
    "48465300-0000-11aa-aa11-00306543ecac": "Apple HFS+",
    "7c3457ef-0000-11aa-aa11-00306543ecac": "Apple APFS",
    "21686148-6449-6e6f-744e-656564454649": "BIOS boot",
}


@dataclass
class Partition:
    index: int
    offset: int          # bytes from start of source
    size: int            # bytes
    type_name: str
    scheme: str          # MBR / GPT / Found / Whole
    label: str = ""
    fs: str = ""         # detected file system
    found_by_search: bool = False

    def title(self) -> str:
        label = f" '{self.label}'" if self.label else ""
        return f"Partition {self.index}{label} [{self.fs or self.type_name}]"


def detect_fs(boot: bytes) -> str:
    """Identify a file system from its first sector."""
    if len(boot) < 512:
        return ""
    oem = boot[3:11]
    if oem == b"NTFS    ":
        return "NTFS"
    if oem == b"EXFAT   ":
        return "exFAT"
    if oem == b"-FVE-FS-":
        return "BitLocker"
    if boot[0x52:0x5A] == b"FAT32   ":
        return "FAT32"
    if boot[0x36:0x3B] in (b"FAT12", b"FAT16", b"FAT  "):
        return "FAT"
    if boot[0:4] == b"ReFS" or boot[3:7] == b"ReFS":
        return "ReFS"
    # Generic FAT BPB sanity (some formatters omit the type string)
    if boot[510:512] == b"\x55\xaa" and boot[0] in (0xEB, 0xE9):
        bps = struct.unpack_from("<H", boot, 11)[0]
        spc = boot[13]
        if bps in (512, 1024, 2048, 4096) and spc and spc & (spc - 1) == 0 and boot[16] in (1, 2):
            return "FAT"
    return ""


def detect_fs_extra(src: BlockSource, offset: int) -> str:
    """Detect file systems whose signatures are not in the first sector."""
    sb = src.read(offset + 1024, 1024)
    if len(sb) >= 0x3A and sb[0x38:0x3A] == b"\x53\xef":
        return "ext"
    if sb[:2] in (b"H+", b"HX"):
        return "HFS+"
    apfs = src.read(offset + 32, 4)
    if apfs == b"NXSB":
        return "APFS"
    return ""


def _mbr_entries(sector: bytes):
    for i in range(4):
        e = sector[446 + 16 * i: 462 + 16 * i]
        ptype = e[4]
        lba, count = struct.unpack_from("<II", e, 8)
        if ptype and count:
            yield ptype, lba, count, e[0]


def parse_gpt(src: BlockSource) -> list[Partition] | None:
    for ss in sorted({src.sector_size, 512, 4096}):
        hdr = src.read(ss, 512)
        if hdr[:8] != b"EFI PART":
            continue
        hsize = struct.unpack_from("<I", hdr, 12)[0]
        crc = struct.unpack_from("<I", hdr, 16)[0]
        h = bytearray(hdr[:hsize])
        h[16:20] = b"\0\0\0\0"
        header_ok = (zlib.crc32(bytes(h)) & 0xFFFFFFFF) == crc
        entries_lba, n_entries, entry_size = struct.unpack_from("<QII", hdr, 72)
        if not 0 < n_entries <= 1024 or not 128 <= entry_size <= 1024:
            continue
        table = src.read(entries_lba * ss, n_entries * entry_size)
        parts = []
        for i in range(n_entries):
            e = table[i * entry_size:(i + 1) * entry_size]
            if len(e) < 128 or e[:16] == b"\0" * 16:
                continue
            tguid = str(uuid.UUID(bytes_le=e[:16]))
            first, last = struct.unpack_from("<QQ", e, 32)
            name = e[56:128].decode("utf-16-le", "replace").split("\0")[0]
            if last < first:
                continue
            p = Partition(len(parts) + 1, first * ss, (last - first + 1) * ss,
                          GPT_TYPES.get(tguid, tguid), "GPT", name)
            parts.append(p)
        if not header_ok:
            for p in parts:
                p.type_name += " (GPT header CRC mismatch)"
        return parts
    return None


def parse_mbr(src: BlockSource) -> list[Partition] | None:
    ss = 512 if src.sector_size not in (512, 4096) else src.sector_size
    mbr = src.read(0, 512)
    if len(mbr) < 512 or mbr[510:512] != b"\x55\xaa":
        return None
    # A volume boot sector also ends in 55AA; don't mistake it for an MBR.
    if detect_fs(mbr):
        return None
    entries = list(_mbr_entries(mbr))
    if not entries or any(status not in (0, 0x80) for *_x, status in entries):
        return None
    parts: list[Partition] = []
    for ptype, lba, count, _st in entries:
        if ptype == 0xEE:
            return None  # protective MBR; GPT parsing failed
        if ptype in EXTENDED_TYPES:
            ext_base = lba
            ebr_lba = lba
            seen = set()
            while ebr_lba not in seen and len(parts) < 128:
                seen.add(ebr_lba)
                ebr = src.read(ebr_lba * ss, 512)
                if ebr[510:512] != b"\x55\xaa":
                    break
                ents = list(_mbr_entries(ebr))
                nxt = None
                for t, l2, c2, _s in ents:
                    if t in EXTENDED_TYPES:
                        nxt = ext_base + l2
                    else:
                        parts.append(Partition(len(parts) + 1, (ebr_lba + l2) * ss, c2 * ss,
                                               MBR_TYPES.get(t, f"0x{t:02X}") + " (logical)", "MBR"))
                if nxt is None:
                    break
                ebr_lba = nxt
        else:
            parts.append(Partition(len(parts) + 1, lba * ss, count * ss,
                                   MBR_TYPES.get(ptype, f"0x{ptype:02X}"), "MBR"))
    return parts


def list_partitions(src: BlockSource) -> list[Partition]:
    """Partitions on a source. A source holding a bare volume returns one 'Whole' entry."""
    first = src.read(0, 512)
    fs0 = detect_fs(first)
    if fs0:
        p = Partition(0, 0, src.size, fs0, "Whole", fs=fs0)
        return [p]
    parts = parse_gpt(src)
    if parts is None:
        parts = parse_mbr(src) or []
    for p in parts:
        boot = src.read(p.offset, 512)
        p.fs = detect_fs(boot) or detect_fs_extra(src, p.offset)
    return parts


def search_lost_partitions(src: BlockSource, progress=None, cancel: CancelToken | None = None,
                           step: int = 512, chunk: int = 16 << 20) -> list[Partition]:
    """Scan the whole source for volume boot sectors (NTFS, FAT, exFAT).

    Reports volumes whose start/size are consistent with their boot sector, including
    ones whose partition table entry was deleted or overwritten."""
    found: dict[int, Partition] = {}
    pos = 0
    total = src.size
    while pos < total:
        if cancel:
            cancel.check()
        data = src.read(pos, chunk)
        if not data:
            break
        # Fast prefilter: boot sectors end with 55AA at +510
        for i in range(0, len(data) - 511, step):
            if data[i + 510] != 0x55 or data[i + 511] != 0xAA:
                continue
            sec = data[i:i + 512]
            fs = detect_fs(sec)
            if not fs or fs in ("BitLocker",):
                continue
            off = pos + i
            size = _volume_size_from_boot(sec, fs)
            if not size:
                continue
            # NTFS keeps a backup boot sector in the last sector of the volume
            if fs == "NTFS" and off - size + 512 >= 0:
                bps = struct.unpack_from("<H", sec, 11)[0] or 512
                total_sec = struct.unpack_from("<Q", sec, 40)[0]
                start = off - total_sec * bps
                if start >= 0 and start not in found and src.read(start, 512)[:11] == sec[:11] \
                        and start != off:
                    found.setdefault(start, Partition(0, start, size, "NTFS (from backup boot sector)",
                                                      "Found", fs="NTFS", found_by_search=True))
            found.setdefault(off, Partition(0, off, size, fs, "Found", fs=fs, found_by_search=True))
        pos += len(data)
        if progress:
            progress(min(pos, total), total, f"Searching for partitions… {len(found)} found")
    parts = sorted(found.values(), key=lambda p: p.offset)
    for i, p in enumerate(parts, 1):
        p.index = i
    return parts


def _volume_size_from_boot(sec: bytes, fs: str) -> int:
    try:
        if fs == "NTFS":
            bps = struct.unpack_from("<H", sec, 11)[0]
            total = struct.unpack_from("<Q", sec, 40)[0]
            if bps not in (512, 1024, 2048, 4096) or not total:
                return 0
            return (total + 1) * bps  # +1: backup boot sector lives past "total"
        if fs == "exFAT":
            length = struct.unpack_from("<Q", sec, 72)[0]
            shift = sec[108]
            if not 9 <= shift <= 12 or not length:
                return 0
            return length << shift
        if fs in ("FAT", "FAT32"):
            bps = struct.unpack_from("<H", sec, 11)[0]
            t16 = struct.unpack_from("<H", sec, 19)[0]
            t32 = struct.unpack_from("<I", sec, 32)[0]
            if bps not in (512, 1024, 2048, 4096):
                return 0
            return (t16 or t32) * bps
    except struct.error:
        return 0
    return 0


def partition_source(src: BlockSource, p: Partition) -> SubSource:
    return SubSource(src, p.offset, p.size, f"{src.name} – {p.title()}")
