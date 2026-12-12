"""Save found files to a destination folder, plus a CSV/JSON report."""
from __future__ import annotations

import csv
import datetime as _dt
import hashlib
import json
import os
import re
from dataclasses import asdict, dataclass

from .model import CancelToken, FileEntry

_BAD = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)),
             *(f"LPT{i}" for i in range(1, 10))}


def safe_name(name: str) -> str:
    name = _BAD.sub("_", name).rstrip(". ") or "_"
    if name.split(".")[0].upper() in _RESERVED:
        name = "_" + name
    return name[:200]


def unique_path(path: str) -> str:
    if not os.path.exists(path):
        return path
    base, ext = os.path.splitext(path)
    i = 1
    while os.path.exists(f"{base} ({i}){ext}"):
        i += 1
    return f"{base} ({i}){ext}"


def same_drive(dest: str, source_letter: str | None) -> bool:
    if not source_letter:
        return False
    drive = os.path.splitdrive(os.path.abspath(dest))[0].rstrip(":").upper()
    return drive == source_letter.upper()


@dataclass
class RecoveredItem:
    source_path: str
    saved_as: str
    size: int
    written: int
    deleted: bool
    confidence: str
    sha256: str
    status: str


def collect_files(entries: list[FileEntry], deleted_only: bool = False) -> list[FileEntry]:
    out, seen = [], set()
    for e in entries:
        for f in e.walk():
            if f.is_dir or id(f) in seen:
                continue
            if deleted_only and not f.deleted:
                continue
            seen.add(id(f))
            out.append(f)
    return out


def recover(entries: list[FileEntry], dest: str, keep_tree: bool = True, deleted_only: bool = False,
            progress=None, cancel: CancelToken | None = None) -> list[RecoveredItem]:
    files = collect_files(entries, deleted_only)
    total_bytes = sum(f.size for f in files) or 1
    done_bytes = 0
    os.makedirs(dest, exist_ok=True)
    report: list[RecoveredItem] = []
    for f in files:
        if cancel:
            cancel.check()
        if keep_tree:
            parts = [safe_name(p) for p in f.path.strip("/").split("/")]
            target = os.path.join(dest, *parts)
        else:
            target = os.path.join(dest, safe_name(f.name))
        os.makedirs(os.path.dirname(target), exist_ok=True)
        target = unique_path(target)
        h = hashlib.sha256()
        written = 0
        status = "ok"
        try:
            with open(target, "wb") as out:
                for block in f.iter_content():
                    if cancel:
                        cancel.check()
                    out.write(block)
                    h.update(block)
                    written += len(block)
                    if progress:
                        progress(done_bytes + written, total_bytes, f"Recovering {f.name}")
            if written != f.size:
                status = f"incomplete ({written:,} of {f.size:,} bytes)"
            ts = f.modified or f.created
            if ts:
                t = ts.timestamp() if ts.tzinfo else ts.replace(tzinfo=None).timestamp()
                at = f.accessed.timestamp() if f.accessed else t
                os.utime(target, (at, t))
        except OSError as exc:
            status = f"error: {exc}"
        done_bytes += f.size
        report.append(RecoveredItem(f.path, target, f.size, written, f.deleted, f.confidence,
                                    h.hexdigest(), status))
    write_report(report, dest)
    return report


def write_report(report: list[RecoveredItem], dest: str) -> str:
    stamp = _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    csv_path = os.path.join(dest, f"unearth-report-{stamp}.csv")
    with open(csv_path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["source_path", "saved_as", "size", "written", "deleted", "confidence",
                    "sha256", "status"])
        for r in report:
            w.writerow([r.source_path, r.saved_as, r.size, r.written, r.deleted, r.confidence,
                        r.sha256, r.status])
    with open(csv_path[:-4] + ".json", "w", encoding="utf-8") as fh:
        json.dump([asdict(r) for r in report], fh, indent=1)
    return csv_path
