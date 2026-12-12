"""Recovery from disks formatted and written by Windows itself.

Create them first (Administrator terminal):  python tests\\make_windows_images.py
"""
import hashlib
import json
import os

import pytest

from unearth.core.partitions import list_partitions, partition_source
from unearth.core.source import FileSource
from unearth.fs import scan_volume

DIR = os.path.join(os.path.dirname(__file__), "real_images")
MANIFEST = os.path.join(DIR, "manifest.json")
pytestmark = pytest.mark.skipif(not os.path.exists(MANIFEST),
                                reason="run tests/make_windows_images.py as administrator first")


def _manifest():
    with open(MANIFEST) as fh:
        return json.load(fh)


@pytest.mark.parametrize("fs", ["NTFS", "exFAT", "FAT32"])
def test_windows_volume(fs):
    m = _manifest().get(fs)
    if not m:
        pytest.skip(f"no {fs} image")
    src = FileSource(os.path.join(DIR, m["image"]))
    parts = [p for p in list_partitions(src) if p.fs]
    assert parts, "no partition found"
    res = scan_volume(partition_source(src, parts[0]), parts[0].fs)
    found = {}
    for e in res.root.walk():
        if not e.is_dir:
            found.setdefault(e.path, []).append(e)
    problems = []
    for path, exp in m["files"].items():
        cands = found.get(path)
        if not cands:
            problems.append(f"missing {path}")
            continue
        ok = False
        for e in cands:
            if e.deleted != exp["deleted"] or e.size != exp["size"]:
                continue
            h = hashlib.sha256()
            for b in e.iter_content():
                h.update(b)
            if h.hexdigest() == exp["sha256"]:
                ok = True
                break
        if not ok:
            e = cands[0]
            problems.append(f"bad {path}: deleted={e.deleted} size={e.size} conf={e.confidence} note={e.note}")
    assert not problems, "\n".join(problems)


def test_windows_quick_formatted_ntfs():
    """Files on an NTFS volume that Windows quick-formatted come back with names."""
    from unearth.core.deepscan import deep_scan
    m = _manifest().get("NTFS_FORMATTED")
    if not m:
        pytest.skip("no formatted image")
    res = deep_scan(FileSource(os.path.join(DIR, m["image"])), types=set())
    found = {}
    for tree in res.root.children:
        for e in tree.walk():
            if not e.is_dir:
                found[e.path[len(tree.path):]] = e
    ok = 0
    for path, exp in m["files"].items():
        e = found.get(path)
        if e and e.size == exp["size"]:
            h = hashlib.sha256()
            for b in e.iter_content():
                h.update(b)
            ok += h.hexdigest() == exp["sha256"]
    # The new MFT overwrites the first records, so a few files may be gone for good.
    assert ok >= 0.8 * len(m["files"]), f"only {ok}/{len(m['files'])} recovered intact"
