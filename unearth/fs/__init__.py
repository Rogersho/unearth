"""File system parsers."""
from __future__ import annotations

from ..core.model import CancelToken, ScanResult
from ..core.source import BlockSource


def scan_volume(src: BlockSource, fs: str, title: str = "", progress=None,
                cancel: CancelToken | None = None) -> ScanResult:
    """Parse a volume and return every existing and deleted file found."""
    if fs == "NTFS":
        from .ntfs import NTFSVolume
        return NTFSVolume(src).scan(title or src.name, progress, cancel)
    if fs in ("FAT", "FAT32"):
        from .fat import FATVolume
        return FATVolume(src).scan(title or src.name, progress, cancel)
    if fs == "exFAT":
        from .exfat import ExFATVolume
        return ExFATVolume(src).scan(title or src.name, progress, cancel)
    if fs == "BitLocker":
        raise ValueError("This volume is BitLocker-encrypted. Unlock it in Windows first, "
                         "then scan the unlocked drive letter.")
    raise ValueError(f"File system '{fs or 'unknown'}' is not supported yet. "
                     "Use Deep Scan (file carving) to recover files by signature.")


SUPPORTED = ("NTFS", "FAT", "FAT32", "exFAT")
