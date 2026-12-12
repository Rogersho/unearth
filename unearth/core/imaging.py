"""Byte-for-byte disk imaging with bad-sector skipping and SHA-256."""
from __future__ import annotations

import hashlib
import json
import os

from .model import CancelToken
from .source import BlockSource


def create_image(src: BlockSource, dest: str, progress=None, cancel: CancelToken | None = None,
                 chunk: int = 4 << 20) -> dict:
    """Copy src to `dest`. Unreadable sectors are written as zeros and listed in
    `<dest>.json` so they can be retried later."""
    if os.path.exists(dest):
        raise FileExistsError(dest)
    h = hashlib.sha256()
    pos = 0
    before = set(src.bad_sectors)
    with open(dest, "wb") as out:
        while pos < src.size:
            if cancel:
                cancel.check()
            n = min(chunk, src.size - pos)
            data = src._read_uncached(pos, n)
            if len(data) < n:
                data += b"\0" * (n - len(data))
            out.write(data)
            h.update(data)
            pos += n
            if progress:
                bad = len(src.bad_sectors) - len(before)
                progress(pos, src.size, f"Imaging… {bad} bad sectors" if bad else "Imaging…")
    bad = sorted(src.bad_sectors - before)
    meta = {"source": src.name, "size": src.size, "sector_size": src.sector_size,
            "sha256": h.hexdigest(), "bad_sectors": bad}
    with open(dest + ".json", "w", encoding="utf-8") as fh:
        json.dump(meta, fh, indent=1)
    return meta
