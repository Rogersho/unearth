"""Signature-based file carving.

Finds files by their header "magic bytes" anywhere on a source, then computes each
file's real length by walking that format's own structure (JPEG markers, PNG chunks,
ZIP central directory, MP4 boxes, ...). Works when no file system is left at all.
"""
from __future__ import annotations

import re
import struct
from dataclasses import dataclass
from typing import Callable

from .extents import ExtentProvider, Extents
from .model import FAIR, GOOD, CancelToken, FileEntry, ScanResult
from .source import BlockSource

MB = 1 << 20


@dataclass
class Signature:
    ext: str
    group: str
    magic: bytes
    sizer: Callable[["Reader", int], tuple[int, str] | None]  # -> (size, ext) or None
    max_size: int = 200 * MB
    offset: int = 0   # where the magic sits relative to the file start


class Reader:
    """Byte access with a small window cache, used by the format walkers."""

    def __init__(self, src: BlockSource) -> None:
        self.src = src

    def read(self, off: int, n: int) -> bytes:
        return self.src.read(off, n)

    def find(self, needle: bytes, start: int, limit: int, last: bool = False,
             chunk: int = 4 * MB) -> int:
        """Find needle in [start, start+limit). Returns absolute offset or -1."""
        end = min(start + limit, self.src.size)
        pos = start
        found = -1
        overlap = len(needle) - 1
        while pos < end:
            data = self.src.read(pos, min(chunk, end - pos) + overlap)
            idx = data.rfind(needle) if last else data.find(needle)
            if idx >= 0 and pos + idx < end:
                if not last:
                    return pos + idx
                found = pos + idx
            pos += chunk
        return found


# --------------------------------------------------------------------- sizers
def size_jpeg(r: Reader, off: int):
    pos = off + 2
    limit = off + 100 * MB
    while pos < limit:
        hdr = r.read(pos, 4)
        if len(hdr) < 4 or hdr[0] != 0xFF:
            return None
        marker = hdr[1]
        if marker == 0xFF:          # fill byte
            pos += 1
            continue
        if marker == 0xD9:          # end of image
            return pos + 2 - off, "jpg"
        if marker == 0x01 or 0xD0 <= marker <= 0xD7:
            pos += 2
            continue
        seglen = struct.unpack(">H", hdr[2:4])[0]
        if seglen < 2:
            return None
        pos += 2 + seglen
        if marker != 0xDA:
            continue
        # Start of scan: skip entropy-coded data up to the next real marker
        while True:
            buf = r.read(pos, MB)
            if len(buf) < 2:
                return None
            i = 0
            hit = -1
            while True:
                i = buf.find(b"\xff", i)
                if i < 0 or i + 1 >= len(buf):
                    break
                m = buf[i + 1]
                if m == 0x00 or m == 0xFF or 0xD0 <= m <= 0xD7:
                    i += 1
                    continue
                hit = i
                break
            if hit >= 0:
                pos += hit
                break
            pos += len(buf) - 1
            if pos > limit:
                return None
    return None


def size_png(r: Reader, off: int):
    pos = off + 8
    for _ in range(100000):
        h = r.read(pos, 8)
        if len(h) < 8:
            return None
        length, ctype = struct.unpack(">I4s", h)
        if length > 0x7FFFFFFF or not ctype.isalpha():
            return None
        pos += 12 + length
        if ctype == b"IEND":
            return pos - off, "png"
    return None


def size_gif(r: Reader, off: int):
    h = r.read(off, 13)
    flags = h[10]
    pos = off + 13
    if flags & 0x80:
        pos += 3 * (2 << (flags & 7))
    for _ in range(1_000_000):
        b = r.read(pos, 1)
        if not b:
            return None
        if b == b";":
            return pos + 1 - off, "gif"
        if b == b"!":
            pos += 2
        elif b == b",":
            d = r.read(pos, 10)
            pos += 10
            if d[9] & 0x80:
                pos += 3 * (2 << (d[9] & 7))
            pos += 1  # LZW min code size
        else:
            return None
        while True:  # sub-blocks
            n = r.read(pos, 1)
            if not n:
                return None
            pos += 1 + n[0]
            if n[0] == 0:
                break
    return None


def size_bmp(r: Reader, off: int):
    h = r.read(off, 54)
    size, res, data_off, dib = struct.unpack_from("<IIII", h, 2)
    if res != 0 or dib not in (12, 40, 52, 56, 108, 124) or not 26 <= data_off < size or size > 500 * MB:
        return None
    return size, "bmp"


def size_riff(r: Reader, off: int):
    h = r.read(off, 12)
    size = struct.unpack_from("<I", h, 4)[0] + 8
    kind = h[8:12]
    ext = {b"WAVE": "wav", b"AVI ": "avi", b"WEBP": "webp", b"ACON": "ani", b"RMID": "mid"}.get(kind)
    if not ext or size < 12:
        return None
    return size + (size & 1), ext


def size_pdf(r: Reader, off: int):
    head = r.read(off, 8)
    if not re.match(rb"%PDF-\d\.\d", head):
        return None
    end = r.find(b"%%EOF", off, 200 * MB)
    if end < 0:
        return None
    # Incremental updates append more %%EOF markers shortly after.
    while True:
        nxt = r.find(b"%%EOF", end + 5, 2 * MB)
        between = r.read(end + 5, max(0, min(nxt - end - 5, 64))) if nxt > 0 else b""
        if nxt < 0 or b"%PDF-" in r.read(end + 5, max(0, nxt - end - 5)):
            break
        if not between.strip(b"\r\n \t"):
            break
        end = nxt
    tail = r.read(end + 5, 2)
    extra = len(tail) - len(tail.lstrip(b"\r\n"))
    return end + 5 + extra - off, "pdf"


OOXML = {"word/": "docx", "xl/": "xlsx", "ppt/": "pptx", "visio/": "vsdx"}


def size_zip(r: Reader, off: int):
    eocd = r.find(b"PK\x05\x06", off + 30, 500 * MB)
    if eocd < 0:
        return None
    e = r.read(eocd, 22)
    cd_size, cd_off = struct.unpack_from("<II", e, 12)
    clen = struct.unpack_from("<H", e, 20)[0]
    total = eocd + 22 + clen - off
    ext = "zip"
    cd = r.read(off + cd_off, min(cd_size, MB)) if cd_off < total else b""
    if b"[Content_Types].xml" in cd:
        for k, v in OOXML.items():
            if k.encode() in cd:
                ext = v
                break
    elif r.read(off + 30, 8) == b"mimetype":
        mt = r.read(off + 38, 80)
        for mime, x in ((b"opendocument.text", "odt"), (b"opendocument.spreadsheet", "ods"),
                        (b"opendocument.presentation", "odp"), (b"epub", "epub")):
            if mime in mt:
                ext = x
    elif b"AndroidManifest.xml" in cd:
        ext = "apk"
    elif b"META-INF/MANIFEST.MF" in cd:
        ext = "jar"
    return total, ext


def size_7z(r: Reader, off: int):
    h = r.read(off, 32)
    nh_off, nh_size = struct.unpack_from("<QQ", h, 12)
    total = 32 + nh_off + nh_size
    if not nh_size or total > 8 << 30:
        return None
    return total, "7z"


def size_rar(r: Reader, off: int):
    h = r.read(off, 8)
    if h[6:7] == b"\x00":     # RAR 4.x: blocks until end-of-archive (0x7B)
        pos = off + 7
        for _ in range(1_000_000):
            b = r.read(pos, 11)
            if len(b) < 7:
                return None
            _crc, btype, flags, bsize = struct.unpack_from("<HBHH", b)
            if bsize < 7:
                return None
            add = struct.unpack_from("<I", b, 7)[0] if (flags & 0x8000) and len(b) >= 11 else 0
            pos += bsize + add
            if btype == 0x7B:
                return pos - off, "rar"
        return None
    if h[6:8] == b"\x01\x00":  # RAR 5: vint-encoded headers, end-of-archive type 5
        pos = off + 8

        def vint(p):
            v, s = 0, 0
            for i in range(10):
                b = r.read(p + i, 1)
                if not b:
                    return None, p
                v |= (b[0] & 0x7F) << s
                s += 7
                if not b[0] & 0x80:
                    return v, p + i + 1
            return None, p
        for _ in range(1_000_000):
            hsize, p = vint(pos + 4)
            if hsize is None:
                return None
            body = p
            htype, p = vint(p)
            hflags, p = vint(p)
            if htype is None or hflags is None:
                return None
            data = 0
            if hflags & 1:
                _extra, p = vint(p)
            if hflags & 2:
                data, p = vint(p)
            pos = body + hsize + (data or 0)
            if htype == 5:
                return pos - off, "rar"
    return None


ISO_TOP = {b"ftyp", b"moov", b"mdat", b"free", b"skip", b"wide", b"uuid", b"meta", b"pdin",
           b"moof", b"mfra", b"sidx", b"styp", b"emsg", b"prft", b"pnot", b"junk", b"iinf",
           b"iloc", b"idat", b"iref", b"pitm", b"jP  ", b"jp2h", b"jp2c"}
BRANDS = {b"heic": "heic", b"heix": "heic", b"mif1": "heic", b"msf1": "heic", b"avif": "avif",
          b"qt  ": "mov", b"M4A ": "m4a", b"M4B ": "m4b", b"M4V ": "m4v", b"3gp4": "3gp",
          b"3gp5": "3gp", b"3g2a": "3g2", b"crx ": "cr3", b"jp2 ": "jp2"}


def size_isobmff(r: Reader, off: int):
    h = r.read(off, 12)
    brand = h[8:12]
    ext = BRANDS.get(brand, "mp4")
    pos = off
    seen_media = False
    for _ in range(100000):
        b = r.read(pos, 16)
        if len(b) < 8:
            break
        size, btype = struct.unpack(">I4s", b[:8])
        if btype not in ISO_TOP:
            break
        if size == 1:
            size = struct.unpack(">Q", b[8:16])[0]
        elif size == 0:
            break  # "to end of file": unknown here
        if size < 8:
            break
        if btype in (b"mdat", b"moov", b"meta", b"idat", b"jp2c"):
            seen_media = True
        pos += size
        if pos - off > 16 << 30:
            return None
    if pos == off or not seen_media:
        return None
    return pos - off, ext


def size_sqlite(r: Reader, off: int):
    h = r.read(off, 100)
    ps = struct.unpack_from(">H", h, 16)[0]
    ps = 65536 if ps == 1 else ps
    pages = struct.unpack_from(">I", h, 28)[0]
    if ps < 512 or ps & (ps - 1) or not pages:
        return None
    return ps * pages, "sqlite"


def size_ebml(r: Reader, off: int):
    def vint(p):
        b = r.read(p, 8)
        if not b or b[0] == 0:
            return None, None
        n = 8 - b[0].bit_length() + 1
        v = b[0] & ((1 << (8 - n)) - 1)
        for k in range(1, n):
            v = (v << 8) | b[k]
        return v, n
    # EBML header element
    _id = 4
    hsize, n = vint(off + 4)
    if hsize is None:
        return None
    head = r.read(off + 4 + n, hsize)
    ext = "webm" if b"webm" in head else "mkv"
    seg = off + 4 + n + hsize
    if r.read(seg, 4) != b"\x18\x53\x80\x67":
        return None
    ssize, n2 = vint(seg + 4)
    if ssize is None or ssize == (1 << (7 * n2)) - 1:  # unknown size (live stream)
        return None
    return seg + 4 + n2 + ssize - off, ext


def size_ogg(r: Reader, off: int):
    pos = off
    for _ in range(10_000_000):
        h = r.read(pos, 27)
        if len(h) < 27 or h[:4] != b"OggS":
            return (pos - off, "ogg") if pos > off else None
        nseg = h[26]
        segs = r.read(pos + 27, nseg)
        pos += 27 + nseg + sum(segs)
        if h[5] & 0x04:  # end of stream
            return pos - off, "ogg"
    return None


MP3_BITRATES = {
    (1, 3): [0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320],
    (2, 3): [0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160],
}
MP3_RATES = {1: [44100, 48000, 32000], 2: [22050, 24000, 16000], 25: [11025, 12000, 8000]}


def size_mp3(r: Reader, off: int):
    h = r.read(off, 10)
    tag = ((h[6] & 0x7F) << 21 | (h[7] & 0x7F) << 14 | (h[8] & 0x7F) << 7 | (h[9] & 0x7F)) + 10
    pos = off + tag
    frames = 0
    while frames < 2_000_000:
        f = r.read(pos, 4)
        if len(f) < 4 or f[0] != 0xFF or (f[1] & 0xE0) != 0xE0:
            break
        ver_bits = (f[1] >> 3) & 3
        layer = (f[1] >> 1) & 3
        ver = {3: 1, 2: 2, 0: 25}.get(ver_bits)
        if ver is None or layer != 1:  # layer III only
            break
        br_i = f[2] >> 4
        sr_i = (f[2] >> 2) & 3
        if br_i in (0, 15) or sr_i == 3:
            break
        br = MP3_BITRATES[(1 if ver == 1 else 2, 3)][br_i] * 1000
        sr = MP3_RATES[ver][sr_i]
        pad = (f[2] >> 1) & 1
        flen = (144 if ver == 1 else 72) * br // sr + pad
        pos += flen
        frames += 1
    if frames < 3:
        return None
    if r.read(pos, 3) == b"TAG":
        pos += 128
    return pos - off, "mp3"


def size_exe(r: Reader, off: int):
    h = r.read(off, 64)
    pe = struct.unpack_from("<I", h, 60)[0]
    if not 64 <= pe < 4096 or r.read(off + pe, 4) != b"PE\0\0":
        return None
    coff = r.read(off + pe + 4, 20)
    nsec, = struct.unpack_from("<H", coff, 2)
    opt_size, chars = struct.unpack_from("<HH", coff, 16)
    sec_tab = off + pe + 24 + opt_size
    end = 0
    for i in range(min(nsec, 96)):
        s = r.read(sec_tab + 40 * i, 40)
        raw_size, raw_ptr = struct.unpack_from("<II", s, 16)
        end = max(end, raw_ptr + raw_size)
    if not end:
        return None
    # Authenticode signature sits after the sections (security data directory)
    magic = struct.unpack_from("<H", r.read(off + pe + 24, 2))[0]
    dd = off + pe + 24 + (128 if magic == 0x20B else 112) + 4 * 8
    sig_off, sig_size = struct.unpack("<II", r.read(dd, 8))
    if sig_off and sig_off >= end:
        end = max(end, sig_off + sig_size)
    return end, ("dll" if chars & 0x2000 else "exe")


SIGNATURES: list[Signature] = [
    Signature("jpg", "Images", b"\xff\xd8\xff", size_jpeg, 100 * MB),
    Signature("png", "Images", b"\x89PNG\r\n\x1a\n", size_png, 200 * MB),
    Signature("gif", "Images", b"GIF89a", size_gif, 100 * MB),
    Signature("gif", "Images", b"GIF87a", size_gif, 100 * MB),
    Signature("bmp", "Images", b"BM", size_bmp, 500 * MB),
    Signature("riff", "Media", b"RIFF", size_riff, 4096 * MB),
    Signature("mp4", "Video", b"ftyp", size_isobmff, 16384 * MB, offset=4),
    Signature("mkv", "Video", b"\x1a\x45\xdf\xa3", size_ebml, 16384 * MB),
    Signature("mp3", "Audio", b"ID3", size_mp3, 500 * MB),
    Signature("ogg", "Audio", b"OggS\x00\x02", size_ogg, 1024 * MB),
    Signature("pdf", "Documents", b"%PDF-", size_pdf, 200 * MB),
    Signature("zip", "Documents/Archives", b"PK\x03\x04", size_zip, 4096 * MB),
    Signature("7z", "Archives", b"7z\xbc\xaf\x27\x1c", size_7z, 8192 * MB),
    Signature("rar", "Archives", b"Rar!\x1a\x07", size_rar, 8192 * MB),
    Signature("sqlite", "Databases", b"SQLite format 3\x00", size_sqlite, 4096 * MB),
    Signature("exe", "Programs", b"MZ", size_exe, 1024 * MB),
]

GROUPS = sorted({s.group for s in SIGNATURES})


class CarvedProvider(ExtentProvider):
    pass


def carve(src: BlockSource, title: str = "", progress=None, cancel: CancelToken | None = None,
          types: set[str] | None = None, align: int = 512, skip_found: bool = True,
          start: int = 0, end: int | None = None, chunk: int = 16 * MB, hook=None) -> ScanResult:
    """Carve files from src. `align`=512 checks only sector starts (fast, what almost all
    file systems use); align=1 checks every byte (slow, finds embedded files)."""
    sigs = [s for s in SIGNATURES if types is None or s.ext in types or s.group in types]
    by_group: dict[str, FileEntry] = {}
    root = FileEntry("", is_dir=True)
    provider = CarvedProvider(src)
    reader = Reader(src)
    end = src.size if end is None else min(end, src.size)
    pattern = re.compile(b"|".join(re.escape(m) for m in {s.magic for s in sigs})) if sigs else None
    lookup: dict[bytes, list[Signature]] = {}
    for s in sigs:
        lookup.setdefault(s.magic, []).append(s)
    count = 0
    pos = start
    next_free = start  # skip region already covered by a carved file
    while pos < end:
        if cancel:
            cancel.check()
        data = src.read(pos, min(chunk, end - pos) + 32)
        if not data:
            break
        limit = min(chunk, end - pos)
        if hook:
            hook(pos, data, limit)
        for m in (pattern.finditer(data) if pattern else ()):
            i = m.start()
            if i >= limit:
                break
            for sig in lookup[m.group()]:
                file_off = pos + i - sig.offset
                if file_off < next_free or file_off < start or (align > 1 and file_off % align):
                    continue
                try:
                    res = sig.sizer(reader, file_off)
                except (struct.error, IndexError, ValueError):
                    res = None
                if not res:
                    continue
                size, ext = res
                if size <= 0 or size > sig.max_size or file_off + size > src.size:
                    continue
                count += 1
                group = _group_for(ext, sig.group)
                folder = by_group.get(group)
                if folder is None:
                    folder = by_group[group] = FileEntry(group, is_dir=True)
                    root.add(folder)
                e = FileEntry(f"file{count:06d}_{file_off:012X}.{ext}", size=size, deleted=True,
                              provider=provider, data=Extents([(file_off, size)], size))
                e.confidence = GOOD if size > 64 else FAIR
                e.record_id = file_off
                e.note = f"Carved at offset {file_off:,}; original name and date are not recoverable"
                folder.add(e)
                if skip_found:
                    next_free = file_off + size
                break
        pos += limit
        if progress:
            progress(pos - start, end - start, f"Deep scan… {count:,} files found by content")
    for f in root.children or []:
        f.children.sort(key=lambda x: x.record_id)
    res = ScanResult(title or f"{src.name} – Deep scan", "Carved", root)
    res.info = {"Method": "Signature carving", "Range": f"{start:,} – {end:,}",
                "Files found": f"{count:,}"}
    return res


def _group_for(ext: str, default: str) -> str:
    if ext in ("jpg", "png", "gif", "bmp", "webp", "heic", "avif", "jp2", "cr3"):
        return "Images"
    if ext in ("mp4", "mov", "m4v", "3gp", "3g2", "avi", "mkv", "webm"):
        return "Video"
    if ext in ("mp3", "wav", "ogg", "m4a", "m4b", "mid"):
        return "Audio"
    if ext in ("pdf", "docx", "xlsx", "pptx", "vsdx", "odt", "ods", "odp", "epub"):
        return "Documents"
    if ext in ("zip", "7z", "rar", "jar", "apk"):
        return "Archives"
    return default
