"""Create REAL test disks with Windows itself (needs an Administrator terminal).

For NTFS, exFAT and FAT32 this script:
  1. creates a fixed 128 MB .vhd with diskpart, partitions and formats it with Windows,
  2. writes real files through the Windows file system driver (fsync'd to disk),
  3. deletes some of them normally (os.remove / rmtree), exactly like a user would,
  4. detaches the disk and records expected SHA-256 hashes in manifest.json.

Then `pytest tests/test_real_windows.py` checks Unearth finds and recovers every file.

    python tests\\make_windows_images.py
"""
from __future__ import annotations

import hashlib
import json
import os
import random
import shutil
import string
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "real_images")
FILESYSTEMS = {"NTFS": "UN_NTFS", "exFAT": "UN_EXFAT", "FAT32": "UN_FAT32"}


def diskpart(script: str) -> str:
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as fh:
        fh.write(script)
    try:
        r = subprocess.run(["diskpart", "/s", fh.name], capture_output=True, text=True)
        if r.returncode:
            raise RuntimeError(f"diskpart failed:\n{r.stdout}\n{r.stderr}")
        return r.stdout
    finally:
        os.unlink(fh.name)


def drive_of(label: str) -> str:
    for _ in range(30):
        r = subprocess.run(["powershell", "-NoProfile", "-Command",
                            f"(Get-Volume -FileSystemLabel '{label}' -ErrorAction SilentlyContinue).DriveLetter"],
                           capture_output=True, text=True)
        letter = r.stdout.strip()
        if letter:
            return letter[0] + ":\\"
        time.sleep(1)
    raise RuntimeError(f"volume {label} did not get a drive letter")


def payload(n: int, seed: int, text: bool = False) -> bytes:
    rnd = random.Random(seed)
    if text:
        words = ["".join(rnd.choices(string.ascii_lowercase, k=rnd.randint(2, 9))) for _ in range(300)]
        out = " ".join(rnd.choice(words) for _ in range(n // 5))
        return out.encode()[:n]
    return rnd.randbytes(n)


def write(path: str, data: bytes) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())


def build(fs: str, label: str) -> dict:
    vhd = os.path.join(OUT, f"{fs.lower()}.vhd")
    if os.path.exists(vhd):
        os.remove(vhd)
    diskpart(f'create vdisk file="{vhd}" maximum=128 type=fixed\n'
             f'select vdisk file="{vhd}"\nattach vdisk\n'
             f'create partition primary\nformat fs={fs.lower()} quick label={label}\nassign\n')
    try:
        root = drive_of(label)
        files: dict[str, dict] = {}

        def add(rel: str, data: bytes, deleted: bool):
            write(os.path.join(root, rel), data)
            files["/" + rel.replace("\\", "/")] = {"sha256": hashlib.sha256(data).hexdigest(),
                                                   "size": len(data), "deleted": deleted}

        add("keep/readme.txt", payload(3000, 1, True), False)
        add("keep/photo.bin", payload(700_000, 2), False)
        add("tiny deleted note.txt", payload(300, 3, True), True)          # NTFS: resident data
        add("Documents/Quarterly report 2026.bin", payload(250_000, 4), True)
        add("Documents/big video.bin", payload(6_000_000, 5), True)
        add("Old Projects/src/main.py", payload(12_000, 6, True), True)    # inside a deleted folder
        add("Old Projects/src/util.py", payload(5_000, 7, True), True)
        add("Old Projects/plan.txt", payload(20_000, 8, True), True)
        if fs == "NTFS":
            add("compressed/log.txt", payload(400_000, 9, True), True)
            subprocess.run(["compact", "/c", os.path.join(root, "compressed", "log.txt")],
                           capture_output=True)
            # compact rewrites the file; fsync it again
            fd = os.open(os.path.join(root, "compressed", "log.txt"), os.O_RDWR | getattr(os, "O_BINARY", 0))
            os.fsync(fd)
            os.close(fd)
        # Delete like a user would
        os.remove(os.path.join(root, "tiny deleted note.txt"))
        os.remove(os.path.join(root, "Documents", "Quarterly report 2026.bin"))
        os.remove(os.path.join(root, "Documents", "big video.bin"))
        shutil.rmtree(os.path.join(root, "Old Projects"))
        if fs == "NTFS":
            os.remove(os.path.join(root, "compressed", "log.txt"))
        subprocess.run(["powershell", "-NoProfile", "-Command",
                        f"Write-VolumeCache -DriveLetter {root[0]}"], capture_output=True)
    finally:
        diskpart(f'select vdisk file="{vhd}"\ndetach vdisk\n')
    return {"image": os.path.basename(vhd), "files": files}


def build_formatted() -> dict:
    """NTFS disk with files, then quick-formatted by Windows (all files "lost")."""
    label = "UN_FMT"
    vhd = os.path.join(OUT, "ntfs_formatted.vhd")
    if os.path.exists(vhd):
        os.remove(vhd)
    diskpart(f'create vdisk file="{vhd}" maximum=128 type=fixed\n'
             f'select vdisk file="{vhd}"\nattach vdisk\n'
             f'create partition primary\nformat fs=ntfs quick label={label}\nassign\n')
    files: dict[str, dict] = {}
    try:
        root = drive_of(label)
        for i in range(120):  # enough files that their records lie past the new, small MFT
            rel = f"Projects/batch {i // 40}/item {i:03d}.bin"
            data = payload(3000 + 997 * i, 100 + i)
            write(os.path.join(root, rel), data)
            files["/" + rel] = {"sha256": hashlib.sha256(data).hexdigest(), "size": len(data), "deleted": True}
        subprocess.run(["powershell", "-NoProfile", "-Command",
                        f"Write-VolumeCache -DriveLetter {root[0]}"], capture_output=True)
        r = subprocess.run(["powershell", "-NoProfile", "-Command",
                            f"Format-Volume -DriveLetter {root[0]} -FileSystem NTFS -NewFileSystemLabel {label}2 "
                            "-Force -Confirm:$false"], capture_output=True, text=True)
        if r.returncode:
            raise RuntimeError(f"quick format failed: {r.stderr}")
    finally:
        diskpart(f'select vdisk file="{vhd}"\ndetach vdisk\n')
    return {"image": os.path.basename(vhd), "files": files}


def main() -> int:
    import ctypes
    if not ctypes.windll.shell32.IsUserAnAdmin():
        print("Run this from an Administrator terminal (diskpart needs it).")
        return 1
    os.makedirs(OUT, exist_ok=True)
    manifest = {}
    for fs, label in FILESYSTEMS.items():
        print(f"Building {fs} disk…")
        manifest[fs] = build(fs, label)
    print("Building quick-formatted NTFS disk…")
    manifest["NTFS_FORMATTED"] = build_formatted()
    with open(os.path.join(OUT, "manifest.json"), "w") as fh:
        json.dump(manifest, fh, indent=1)
    print(f"Done: {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
