"""Minimal NTFS image writer for tests (boot sector + MFT records per the on-disk spec).

It is not a full NTFS formatter: there are no directory indexes or $LogFile. It writes
just what recovery tools read (boot sector, MFT records with $STANDARD_INFORMATION,
$FILE_NAME, $DATA, update-sequence fix-ups, data runs, $Bitmap), so formatted /
damaged-volume recovery can be tested without administrator rights.
"""
from __future__ import annotations

import struct

FT = 133_000_000_000_000_000  # some FILETIME in 2022


def _attr_resident(atype: int, value: bytes) -> bytes:
    hdr_len = 0x18
    length = (hdr_len + len(value) + 7) & ~7
    a = bytearray(length)
    struct.pack_into("<IIBBHHH", a, 0, atype, length, 0, 0, hdr_len, 0, 0)
    struct.pack_into("<IHBB", a, 16, len(value), hdr_len, 0, 0)
    a[hdr_len:hdr_len + len(value)] = value
    return bytes(a)


def encode_runs(runs: list[tuple[int, int]]) -> bytes:
    out = bytearray()
    prev = 0
    for lcn, count in runs:
        delta = lcn - prev
        prev = lcn
        lb = (count.bit_length() + 8) // 8
        ob = max(1, (delta.bit_length() + 8) // 8) if delta >= 0 else max(1, ((-delta - 1).bit_length() + 8) // 8)
        out.append((ob << 4) | lb)
        out += count.to_bytes(lb, "little")
        out += delta.to_bytes(ob, "little", signed=True)
    out.append(0)
    return bytes(out)


def _attr_nonresident(atype: int, runs: list[tuple[int, int]], size: int, cluster: int) -> bytes:
    rl = encode_runs(runs)
    clusters = sum(c for _l, c in runs)
    length = (0x40 + len(rl) + 7) & ~7
    a = bytearray(length)
    struct.pack_into("<IIBBHHH", a, 0, atype, length, 1, 0, 0x40, 0, 0)
    struct.pack_into("<QQHH", a, 16, 0, clusters - 1, 0x40, 0)
    struct.pack_into("<QQQ", a, 40, clusters * cluster, size, size)
    a[0x40:0x40 + len(rl)] = rl
    return bytes(a)


def standard_info() -> bytes:
    return struct.pack("<QQQQI12x", FT, FT + 10**7, FT, FT + 2 * 10**7, 0x20)


def file_name(parent: int, pseq: int, name: str, size: int, is_dir: bool) -> bytes:
    n = name.encode("utf-16-le")
    return struct.pack("<QQQQQQQII", parent | (pseq << 48), FT, FT, FT, FT, size, size,
                       0x10000000 if is_dir else 0x20, 0) + bytes([len(name), 1]) + n


def mft_record(num: int, name: str | None, parent: int = 5, *, seq: int = 1, in_use: bool = True,
               is_dir: bool = False, data: bytes | None = None, runs=None, size: int = 0,
               cluster: int = 4096, rec_size: int = 1024) -> bytes:
    attrs = _attr_resident(0x10, standard_info())
    if name is not None:
        attrs += _attr_resident(0x30, file_name(parent, 1, name, size, is_dir))
    if runs is not None:
        attrs += _attr_nonresident(0x80, runs, size, cluster)
    elif data is not None:
        attrs += _attr_resident(0x80, data)
    attr_off = 0x38
    rec = bytearray(rec_size)
    used = attr_off + len(attrs) + 8
    flags = (1 if in_use else 0) | (2 if is_dir else 0)
    usa_cnt = rec_size // 512 + 1
    rec[0:4] = b"FILE"
    struct.pack_into("<HHQHHHHII", rec, 4, 0x30, usa_cnt, 0, seq, 1, attr_off, flags, used, rec_size)
    struct.pack_into("<QHHI", rec, 32, 0, 3, 0, num)
    rec[attr_off:attr_off + len(attrs)] = attrs
    struct.pack_into("<I", rec, attr_off + len(attrs), 0xFFFFFFFF)
    # update sequence: store real sector tails in the array, stamp the USN over them
    usn = b"\x2a\x00"
    rec[0x30:0x32] = usn
    for i in range(1, usa_cnt):
        end = i * 512
        rec[0x30 + 2 * i:0x32 + 2 * i] = rec[end - 2:end]
        rec[end - 2:end] = usn
    return bytes(rec)


def boot_sector(total_sectors: int, mft_lcn: int, mirr_lcn: int, spc: int = 8, serial: int = 0x1234) -> bytes:
    b = bytearray(512)
    b[0:3] = b"\xeb\x52\x90"
    b[3:11] = b"NTFS    "
    struct.pack_into("<HB", b, 11, 512, spc)
    struct.pack_into("<QQQ", b, 40, total_sectors, mft_lcn, mirr_lcn)
    struct.pack_into("<b", b, 64, -10)   # 1024-byte records
    struct.pack_into("<b", b, 68, 1)
    struct.pack_into("<Q", b, 72, serial)
    b[510:512] = b"\x55\xaa"
    return bytes(b)


class Volume:
    """Builds an NTFS-like volume in memory: cluster 4 KiB, MFT at LCN 16, mirror at LCN 8."""

    CLUSTER = 4096
    MFT_LCN = 16
    MIRR_LCN = 8

    def __init__(self, size: int) -> None:
        self.img = bytearray(size)
        self.size = size
        self.n_records = 256
        self.next_lcn = 200  # file data from here on
        self.used: set[int] = set(range(0, self.MFT_LCN + self.n_records * 1024 // self.CLUSTER))

    def put_record(self, num: int, rec: bytes) -> None:
        off = self.MFT_LCN * self.CLUSTER + num * 1024
        self.img[off:off + 1024] = rec

    def alloc(self, data: bytes, fragments: int = 1) -> list[tuple[int, int]]:
        n = max(1, -(-len(data) // self.CLUSTER))
        runs = []
        per = -(-n // fragments)
        done = 0
        while done < n:
            k = min(per, n - done)
            lcn = self.next_lcn
            self.img[lcn * self.CLUSTER:lcn * self.CLUSTER + len(data[done * self.CLUSTER:(done + k) * self.CLUSTER])] = \
                data[done * self.CLUSTER:(done + k) * self.CLUSTER]
            runs.append((lcn, k))
            self.used.update(range(lcn, lcn + k))
            self.next_lcn += k + 3  # leave gaps so fragments are real
            done += k
        return runs

    def system_records(self, mft_records: int) -> None:
        c = self.CLUSTER
        mft_clusters = mft_records * 1024 // c
        self.put_record(0, mft_record(0, "$MFT", runs=[(self.MFT_LCN, mft_clusters)], size=mft_records * 1024))
        self.put_record(1, mft_record(1, "$MFTMirr", runs=[(self.MIRR_LCN, 1)], size=4096))
        self.put_record(5, mft_record(5, ".", 5, is_dir=True))
        bitmap = bytearray(self.size // c // 8)
        for lcn in self.used:
            bitmap[lcn >> 3] |= 1 << (lcn & 7)
        bm_lcn = 150
        self.img[bm_lcn * c:bm_lcn * c + len(bitmap)] = bitmap
        self.put_record(6, mft_record(6, "$Bitmap", runs=[(bm_lcn, -(-len(bitmap) // c))], size=len(bitmap)))
        # $MFTMirr: copy of the first 4 records
        start = self.MFT_LCN * c
        self.img[self.MIRR_LCN * c:self.MIRR_LCN * c + 4096] = self.img[start:start + 4096]
        self.img[0:512] = boot_sector(self.size // 512 - 1, self.MFT_LCN, self.MIRR_LCN)
        self.img[self.size - 512:self.size] = self.img[0:512]  # backup boot sector

    def quick_format(self) -> None:
        """What a quick format does to the old metadata: new boot sector, a fresh small MFT
        written over the start of the old one, a fresh empty $Bitmap. Old records past the
        new MFT's end, and all file data, stay on disk."""
        c = self.CLUSTER
        for num in range(16):
            self.put_record(num, b"\0" * 1024)
        self.used = set(range(0, self.MFT_LCN + 16 * 1024 // c))
        self.system_records(16)
