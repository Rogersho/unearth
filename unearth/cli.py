"""Command-line interface.

    python -m unearth disks
    python -m unearth parts  <source>
    python -m unearth scan   <source> [-p N] [--deleted] [--match *.jpg]
    python -m unearth recover <source> -o DIR [-p N] [--deleted] [--match *.docx]
    python -m unearth carve  <source> [-o DIR] [--types jpg,png,Images]   (deep scan)
    python -m unearth find-partitions <source>
    python -m unearth image  <source> <dest.img>
    python -m unearth gui

<source> is an image file, a drive letter like E:, or \\\\.\\PhysicalDrive1.
"""
from __future__ import annotations

import argparse
import fnmatch
import re
import sys
import time

from .core.model import human_size
from .core.partitions import list_partitions, partition_source, search_lost_partitions
from .core.source import open_source


def resolve(source: str) -> str:
    if re.fullmatch(r"[A-Za-z]:\\?", source):
        return f"\\\\.\\{source[0].upper()}:"
    if re.fullmatch(r"(?i)disk\d+", source):
        return f"\\\\.\\PhysicalDrive{source[4:]}"
    return source


class Bar:
    def __init__(self) -> None:
        self.last = 0.0

    def __call__(self, done, total, msg):
        now = time.time()
        if now - self.last < 0.25 and done != total:
            return
        self.last = now
        pct = f"{100 * done / total:5.1f}% " if total else ""
        sys.stderr.write(f"\r{pct}{msg.replace(chr(8230), '...')[:90]:<90}")
        sys.stderr.flush()

    def end(self):
        sys.stderr.write("\n")


def _volumes(src, part_no):
    parts = list_partitions(src)
    if part_no is not None:
        parts = [p for p in parts if p.index == part_no]
        if not parts:
            sys.exit(f"No partition {part_no}")
    usable = [p for p in parts if p.fs]
    if not usable:
        sys.exit("No recognised file system. Try: find-partitions, or carve (deep scan).")
    return [(p, partition_source(src, p)) for p in usable]


def _scan(src, args):
    from .fs import scan_volume
    results = []
    for p, sub in _volumes(src, args.partition):
        bar = Bar()
        try:
            res = scan_volume(sub, p.fs, p.title(), bar)
        except Exception as exc:  # noqa: BLE001
            bar.end()
            print(f"{p.title()}: {exc}")
            continue
        bar.end()
        results.append(res)
    return results


def _matches(entry, args) -> bool:
    if entry.is_dir:
        return False
    if args.deleted and not entry.deleted:
        return False
    if args.match and not any(fnmatch.fnmatch(entry.name.lower(), m.lower()) for m in args.match):
        return False
    return True


def main(argv=None) -> int:
    from . import APP_NAME, CONTACT, COPYRIGHT, __version__
    ap = argparse.ArgumentParser(prog="unearth", description="Unearth data recovery", epilog=COPYRIGHT)
    ap.add_argument("--version", action="version", version=f"{APP_NAME} {__version__}\n{COPYRIGHT}\nContact: {CONTACT}")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("disks", help="list disks and volumes")
    sub.add_parser("gui", help="start the desktop app")
    for name in ("parts", "find-partitions"):
        s = sub.add_parser(name)
        s.add_argument("source")
    for name in ("scan", "recover"):
        s = sub.add_parser(name)
        s.add_argument("source")
        s.add_argument("-p", "--partition", type=int)
        s.add_argument("--deleted", action="store_true", help="deleted files only")
        s.add_argument("--match", action="append", help="name pattern, e.g. *.jpg (repeatable)")
        if name == "recover":
            s.add_argument("-o", "--out", required=True)
            s.add_argument("--flat", action="store_true", help="don't recreate folders")
    s = sub.add_parser("carve")
    s.add_argument("source")
    s.add_argument("-o", "--out")
    s.add_argument("--types", help="comma list of extensions or groups (Images, Video, ...)")
    s.add_argument("--every-byte", action="store_true", help="not only sector starts (slow)")
    s.add_argument("--no-rebuild", action="store_true",
                   help="skip rebuilding NTFS files from leftover records (names after format)")
    s = sub.add_parser("image")
    s.add_argument("source")
    s.add_argument("dest")
    args = ap.parse_args(argv)

    if args.cmd == "gui":
        from .gui.app import run
        return run()

    if args.cmd == "disks":
        from .core.devices import is_admin, list_disks
        for d in list_disks():
            kind = "SSD" if d.ssd else "HDD" if d.ssd is False else "?"
            print(f"{d.path}  {d.title}  {human_size(d.size)}  {d.bus} {kind}"
                  f"{'  TRIM on' if d.trim else ''}")
            for v in d.volumes:
                print(f"    {v.letter}:  {v.label or '(no label)'}  {v.filesystem}  {human_size(v.size)}")
        if not is_admin():
            print("\nNote: reading disks needs Administrator rights.")
        return 0

    src = open_source(resolve(args.source))
    print(f"Source: {src.name}  {human_size(src.size)}  sector {src.sector_size}")

    if args.cmd == "parts":
        for p in list_partitions(src):
            print(f"  #{p.index:<2} {p.scheme:<5} {p.offset:>15,}  {human_size(p.size):>10}  "
                  f"{p.type_name:<22} fs={p.fs or '?'}  {p.label}")
        return 0

    if args.cmd == "find-partitions":
        bar = Bar()
        found = search_lost_partitions(src, bar)
        bar.end()
        for p in found:
            print(f"  {p.fs:<6} at {p.offset:>15,}  size {human_size(p.size)}  ({p.type_name})")
        return 0

    if args.cmd == "image":
        from .core.imaging import create_image
        bar = Bar()
        meta = create_image(src, args.dest, bar)
        bar.end()
        print(f"SHA-256 {meta['sha256']}, bad sectors: {len(meta['bad_sectors'])}")
        return 0

    if args.cmd == "carve":
        from .core.deepscan import deep_scan
        types = set(t.strip() for t in args.types.split(",")) if args.types else None
        bar = Bar()
        res = deep_scan(src, progress=bar, types=types, align=1 if args.every_byte else 512,
                        rebuild_ntfs=not args.no_rebuild)
        for w in res.warnings:
            print("!", w)
        bar.end()
        files = [e for e in res.root.walk() if not e.is_dir]
        for e in files[:200]:
            print(f"  {e.path:<60} {human_size(e.size):>10}")
        print(f"{len(files):,} files carved")
        if args.out:
            from .core.recover import recover
            bar = Bar()
            rep = recover([res.root], args.out, progress=bar)
            bar.end()
            print(f"Saved {sum(r.status == 'ok' for r in rep)} files to {args.out}")
        return 0

    results = _scan(src, args)
    selected = []
    for res in results:
        st = res.stats()
        print(f"== {res.title}: {st['files']:,} files ({st['deleted_files']:,} deleted), "
              f"{st['folders']:,} folders")
        for w in res.warnings:
            print(f"   ! {w}")
        for e in res.root.walk():
            if _matches(e, args):
                selected.append(e)
                if args.cmd == "scan":
                    flag = "DEL" if e.deleted else "   "
                    print(f"  {flag} {e.path:<70} {human_size(e.size):>10}  {e.confidence}")
    if args.cmd == "recover":
        from .core.recover import recover
        bar = Bar()
        rep = recover(selected, args.out, keep_tree=not args.flat, progress=bar)
        bar.end()
        ok = sum(r.status == "ok" for r in rep)
        print(f"Recovered {ok}/{len(rep)} files to {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
