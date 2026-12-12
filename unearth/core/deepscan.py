"""Deep scan = one read pass over the whole source that both
   * rebuilds NTFS files from leftover MFT records (names + folders survive a format), and
   * carves files by content signature (works for any file system, names are lost).
Carved files that are the same data as a rebuilt file are dropped as duplicates."""
from __future__ import annotations

from .carver import carve
from .mftscan import MFTScanner, data_start_offsets
from .model import CancelToken, FileEntry, ScanResult
from .source import BlockSource


def deep_scan(src: BlockSource, title: str = "", progress=None, cancel: CancelToken | None = None,
              types: set[str] | None = None, align: int = 512, rebuild_ntfs: bool = True,
              carve_files: bool = True) -> ScanResult:
    scanner = MFTScanner(src) if rebuild_ntfs else None

    def prog(done, total, msg):
        if progress:
            extra = f" · {len(scanner.hits):,} file records" if scanner else ""
            progress(done, total, msg + extra)

    carved = carve(src, title, prog, cancel, types=types if carve_files else set(), align=align,
                   hook=scanner.feed if scanner else None)
    root = FileEntry("", is_dir=True)
    res = ScanResult(title or f"{src.name} – Deep scan", "Deep", root)
    res.info = {"Method": "Deep scan"}
    known: set[int] = set()
    rebuilt_files = 0
    if scanner:
        if progress:
            progress(0, 0, f"Rebuilding folders from {len(scanner.hits):,} file records…")
        for tree, geo in scanner.build(progress, cancel):
            root.add(tree)
            known |= data_start_offsets(tree, geo)
            rebuilt_files += sum(1 for e in tree.walk() if not e.is_dir)
            if geo.source.startswith("guessed"):
                res.warnings.append("Volume position for some rebuilt files was guessed; "
                                    "their contents may be wrong.")
    carved_files = 0
    if carve_files and carved.root.children:
        box = FileEntry("Found by content (no names)", is_dir=True, deleted=True)
        box.note = "Recognised by file signature; original names and folders are not recoverable"
        for group in list(carved.root.children):
            group.children = [e for e in group.children if e.record_id not in known]
            carved_files += len(group.children)
            if group.children:
                box.add(group)
        if box.children:
            root.add(box)
    res.info["Rebuilt with names"] = f"{rebuilt_files:,} files"
    res.info["Found by content"] = f"{carved_files:,} files"
    return res
