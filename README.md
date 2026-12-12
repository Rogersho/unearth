# Unearth — free data recovery

![logo](assets/logo.svg)

Recovers deleted and lost files from disks, USB sticks, SD cards and disk images.
**Free for everyone. Every plan costs 0** (see `unearth/licensing/plans.json`).
The full roadmap is in [PLAN.md](PLAN.md).

## Start

Double-click `Unearth.bat`, or:

```
.venv\Scripts\python -m unearth gui
```

To read physical drives, press **Run as admin** in the toolbar (Windows needs administrator
rights for raw disk access). Disk images work without admin.

## What works today

| Feature | Status |
|---|---|
| Drive list with model, bus, SSD/TRIM detection | ✅ |
| MBR + GPT partition tables, lost partition search | ✅ |
| NTFS: existing + deleted files, folder tree, compressed files, recovery chance from $Bitmap | ✅ (real-Windows test: see below) |
| FAT12/16/32: deleted files with long names | ✅ tested |
| exFAT: deleted files | ✅ (real-Windows test: see below) |
| Deep scan (carving): JPG, PNG, GIF, BMP, WebP, HEIC, MP4/MOV, MKV/WebM, AVI, WAV, MP3, OGG, PDF, DOCX/XLSX/PPTX, ODT, ZIP, RAR, 7z, SQLite, EXE/DLL | ✅ tested |
| Preview (images, text, hex), search, filters, tick-to-recover | ✅ |
| Recover with folder tree + dates, CSV/JSON report with SHA-256 | ✅ |
| Disk imaging with bad-sector skipping | ✅ |

## CLI

```
python -m unearth disks
python -m unearth parts  E:
python -m unearth scan   disk.img --deleted --match *.jpg
python -m unearth recover disk.img -o D:\Recovered --deleted
python -m unearth carve  disk1 -o D:\Carved --types Images,Video
python -m unearth image  disk1 D:\backup.img
```

## Build the Windows app

Double-click `build.bat` (needs Inno Setup for the installer: `winget install JRSoftware.InnoSetup`). It creates:

- `dist\installer\Unearth-Setup-0.1.0.exe`, the installer to give to people (no Python needed)
- `dist\Unearth\Unearth.exe`, the same app as a portable folder

When installed, logs go to `%LOCALAPPDATA%\Unearth\logs`.

## Tests

```
.venv\Scripts\python -m pytest tests
```

Real NTFS / exFAT / FAT32 disks made by Windows itself (Administrator terminal, once):

```
.venv\Scripts\python tests\make_windows_images.py
.venv\Scripts\python -m pytest tests\test_real_windows.py -v
```

## Owner

Unearth is created and owned by **Roger**. © 2026 Roger. All rights reserved.
Contact: 0788768148
It is free for everyone to use. Plan prices live in `unearth/licensing/plans.json` (all 0 for now).
The owner name is set in `unearth/__init__.py` (`OWNER`).
