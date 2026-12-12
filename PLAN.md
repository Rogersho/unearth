# Unearth — Data Recovery Suite

**Unearth** is a free, open data recovery tool for Windows, written from scratch.
Logo: `assets/logo.svg` (a disk platter with an upward "lift" arrow, teal → indigo gradient).

> Free for everyone. Every plan costs **$0**. The pricing/plan system is built in
> (`unearth/licensing/plans.json`) so prices or plans can be changed later without
> touching the recovery code.

## Ground rules

1. **Never write to the source.** All disks and images are opened read-only. Recovered
   files must be saved to a *different* drive (the app warns if you pick the same one).
2. **No fake data.** Every list, size, partition and file comes from real bytes on the
   device or image. If something can't be parsed, the app says so.
3. **Work on images when the drive is failing.** Imaging first, recover from the image.

## Tech stack

| Layer | Choice | Why |
|---|---|---|
| Language | Python 3.11 | Already installed, fast to iterate, good binary parsing (`struct`, `mmap`) |
| GUI | PySide6 (Qt 6) | Native-looking, cross-platform, tree/table views, SVG logo |
| Raw disk access | Win32 `CreateFile` on `\\.\PhysicalDriveN` / `\\.\C:` via `ctypes`, sector-aligned reads | Read-only, bypasses the file system |
| Tests | pytest + `pyfatfs` (real 3rd-party FAT formatter) + generated images | Validates parsers against images we did not write by hand |
| Packaging (later) | PyInstaller → single `Unearth.exe` | One-click install for users |

## Core algorithms

- **Partition tables**: MBR (incl. extended/logical chains) and GPT (header + entry array, CRC32 checked).
- **Lost partition search**: sector-by-sector scan for NTFS / FAT / exFAT boot sectors (and NTFS backup boot sector at the end of a volume).
- **NTFS**: boot sector → MFT. Every MFT record is parsed (update-sequence fixups, `$STANDARD_INFORMATION`, `$FILE_NAME`, `$DATA` resident & non-resident data runs). Records with the "in use" flag cleared = deleted files. Folder tree rebuilt from parent references; orphans go under `$Orphans`.
- **FAT12/16/32**: directory entries starting with `0xE5` = deleted; long-file-name (LFN) entries reassembled; cluster chain guessed as contiguous (FAT entries are zeroed on delete).
- **exFAT**: file directory entry sets with the "in use" bit cleared = deleted; `NoFatChain` flag honored.
- **File carving** (raw signatures, works even with no file system): JPEG, PNG, GIF, BMP, WebP, PDF, ZIP/DOCX/XLSX/PPTX, RAR, 7z, MP4/MOV/HEIC (ISO-BMFF boxes), AVI/WAV (RIFF), MP3, SQLite, … Sizes computed from each format's own structure, not guessed.
- **Recovery confidence**: each file is scored (data runs overlapping allocated clusters, header signature matches extension, etc.).

## Phases

### Phase 1 — Core engine ✅ (this build)
- Read-only block sources: physical disks, volumes, image files (`.img`, `.dd`, `.raw`, `.bin`).
- Device enumeration (disks + volumes with sizes) via Win32 IOCTLs.
- MBR + GPT parsing, lost-partition search.
- NTFS, FAT12/16/32, exFAT parsers with deleted-file detection.
- Signature-based file carver.
- Recover-to-folder with tree preservation, file times, and a CSV/JSON report.
- CLI: `python -m unearth list | scan | carve | recover | image`.

### Phase 2 — Desktop app ✅ (this build)
- Main window: device tree, scan, file browser (tree + table), filters (deleted only, type, name, size), search.
- Preview pane: images, text, hex.
- Background scanning with progress + cancel.
- Disk imaging with bad-sector skipping and SHA-256.
- Plans/pricing system (all plans $0), About dialog, logo.

### Phase 3 — Modern-user features (next)
- Session save/resume (scan once, recover later).
- Photo/video focus mode (thumbnail grid of recoverable media).
- Duplicate detection by hash; "recover only newest version".
- S.M.A.R.T. health readout and warning before scanning a dying disk.
- SSD/TRIM detection with an honest "low chance of recovery" banner.
- BitLocker detection (unlock with recovery key via Windows, then scan the unlocked volume).
- Dark/light theme, multi-language UI.

### Phase 4 — More file systems
- ext2/3/4 (inode scan, extents), HFS+ and APFS (catalog/B-tree scan), ReFS (read-only).

### Phase 5 — Advanced
- RAID 0/1/5/6 reconstruction with automatic parameter detection.
- Virtual disk formats: VHD/VHDX, VMDK, E01.
- Network recovery agent.
- Corrupted file repair (JPEG/MP4/ZIP).

### Phase 6 — Distribution
- Done: PyInstaller build (`Unearth.exe`), Inno Setup installer, `build.bat`.
- To do: code signing (removes the Windows SmartScreen warning), auto-update.
- Optional remote plans file (URL in `plans.json`) so pricing can change without a new release.

## Project layout

```
unearth/
  core/        block sources, devices, partitions, carving, recovery, imaging
  fs/          ntfs.py, fat.py, exfat.py
  licensing/   plans.json + plan manager (all free)
  gui/         PySide6 app
  cli.py       command-line interface
assets/        logo.svg
tests/         real image-based tests
```
