"""Unearth desktop app (PySide6).

Flow:  Home (pick a drive) -> Progress (scanning) -> Results (browse, tick, recover) -> Done.
"""
from __future__ import annotations

import os
import sys
import time
import traceback

from PySide6.QtCore import QObject, QSize, Qt, QThread, QTimer, Signal
from PySide6.QtGui import (QAction, QActionGroup, QColor, QFont, QIcon, QImage, QKeySequence, QPixmap,
                           QShortcut)
from PySide6.QtWidgets import (QAbstractItemView, QHeaderView, QApplication, QButtonGroup, QCheckBox, QComboBox,
                               QDialog, QFileDialog, QFrame, QGridLayout, QHBoxLayout, QLabel,
                               QLineEdit, QListView, QListWidget, QListWidgetItem, QMainWindow, QMenu,
                               QMessageBox, QPlainTextEdit, QProgressBar, QPushButton, QScrollArea,
                               QSizePolicy, QSplitter, QStackedWidget, QTableView, QTabWidget, QToolBar,
                               QTreeView, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget, QDockWidget)

from .. import APP_NAME, CONTACT, COPYRIGHT, CREDIT, OWNER, __version__
from ..core import carver
from ..core.devices import is_admin, list_disks, relaunch_as_admin
from ..core.model import FAIR, GOOD, POOR, CancelToken, FileEntry, ScanCancelled, ScanResult, human_size
from ..core.partitions import Partition, detect_fs, list_partitions, partition_source, search_lost_partitions
from ..core.source import BlockSource, open_source
from ..licensing import FEATURES, plans
from . import theme
from .models import (CONF_COLORS, GROUP_ICONS, THUMB, TYPE_GROUPS, FileTableModel, FolderModel,
                     category_counts, filter_entries, type_group)
from .widgets import AddCard, ActionCard, Chip, DriveCard, FlowLayout, hline, icon_label, label, vspacer

FROZEN = bool(getattr(sys, "frozen", False))   # running as the packaged Unearth.exe
# Bundled files (assets/) live next to the code: the project folder, or PyInstaller's _internal.
ROOT_DIR = (getattr(sys, "_MEIPASS", None) if FROZEN else None) or \
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
LOGO = os.path.join(ROOT_DIR, "assets", "logo.svg")
CHECK = os.path.join(ROOT_DIR, "assets", "check.svg")
SUPPORTED_FS = ("NTFS", "FAT", "FAT32", "exFAT")


# ============================================================================ background work
class Worker(QObject):
    progress = Signal(int, int, str)
    done = Signal(object)
    failed = Signal(str)

    def __init__(self, fn) -> None:
        super().__init__()
        self.fn = fn
        self.cancel = CancelToken()

    def run(self) -> None:
        def prog(done, total, msg):
            self.progress.emit(int(done * 1000 / total) if total else -1, 1000, msg)
        try:
            self.done.emit(self.fn(progress=prog, cancel=self.cancel))
        except ScanCancelled:
            self.failed.emit("Cancelled")
        except Exception as exc:  # noqa: BLE001
            import logging
            logging.exception("background task failed")
            self.failed.emit(f"{type(exc).__name__}: {exc}")


def _key(d: dict) -> tuple:
    """Stable identity of a drive/partition/image across refreshes."""
    p = d.get("part")
    return (d.get("kind"), d.get("path"), p.offset if p is not None else d.get("letter"))


def _page() -> QWidget:
    w = QWidget()
    w.setObjectName("page")
    return w


# ============================================================================ home
class HomePage(QWidget):
    def __init__(self, win: "MainWindow") -> None:
        super().__init__()
        self.win = win
        self.selected: DriveCard | None = None

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        outer.addWidget(self.scroll, 1)

        # bottom action panel (appears once a drive is picked)
        self.actions = QFrame()
        self.actions.setObjectName("bottombar")
        al = QVBoxLayout(self.actions)
        al.setContentsMargins(40, 16, 40, 18)
        al.setSpacing(10)
        head = QHBoxLayout()
        head.setSpacing(10)
        head.addWidget(icon_label("drive", theme.ACCENT, 22))
        self.sel_title = label("", "h2")
        head.addWidget(self.sel_title)
        self.sel_sub = label("", "muted")
        head.addWidget(self.sel_sub)
        head.addStretch(1)
        more = QPushButton("More tools")
        more.setIcon(theme.icon("layers", theme.TEXT, 16))
        menu = QMenu(more)
        menu.addAction(theme.icon("map"), "Find lost or deleted partitions", win.find_partitions)
        menu.addAction(theme.icon("save"), "Back up this drive to an image file", win.create_image)
        more.setMenu(menu)
        head.addWidget(more)
        al.addLayout(head)
        self.sel_warn = label("", wrap=True)
        self.sel_warn.setStyleSheet(f"color:{theme.WARN};")
        al.addWidget(self.sel_warn)
        row = QHBoxLayout()
        row.setSpacing(12)
        self.quick = ActionCard("zap", "Quick scan", "Reads the file system. Finds deleted files with their "
                                "original names and folders. Takes seconds to minutes.", True, "Recommended")
        self.deep = ActionCard("layers", "Deep scan", "Reads every sector. Works after formatting or corruption, "
                               "and rebuilds NTFS names and folders where possible. Slower.")
        self.quick.clicked.connect(win.quick_scan)
        self.deep.clicked.connect(win.deep_scan)
        row.addWidget(self.quick)
        row.addWidget(self.deep)
        al.addLayout(row)
        self.actions.hide()
        outer.addWidget(self.actions)

    def rebuild(self, disks, images, results):
        self.selected = None
        self.cards: dict = {}
        self.actions.hide()
        body = _page()
        lay = QVBoxLayout(body)
        lay.setContentsMargins(40, 28, 40, 28)
        lay.setSpacing(10)

        if not self.win.admin:
            ban = QFrame()
            ban.setObjectName("banner")
            bl = QHBoxLayout(ban)
            bl.setContentsMargins(16, 12, 16, 12)
            bl.setSpacing(12)
            bl.addWidget(icon_label("shield", theme.WARN, 22))
            bl.addWidget(label("<b>Administrator access is needed to read drives.</b>  Windows only lets "
                               "administrators read disks directly. Disk images work without it.", wrap=True), 1)
            b = QPushButton("Restart as administrator")
            b.setObjectName("primary")
            b.clicked.connect(self.win.restart_admin)
            bl.addWidget(b)
            lay.addWidget(ban)
            lay.addWidget(vspacer(8))

        lay.addWidget(label("Where did you lose files?", "h1"))
        lay.addWidget(label("Choose the drive, USB stick, memory card or disk image. "
                            "Double-click to start a quick scan.", "muted"))
        lay.addWidget(vspacer(12))

        for disk, items in disks:
            hdr = QHBoxLayout()
            hdr.setSpacing(8)
            hdr.addWidget(icon_label("drive", theme.MUTED, 18))
            hdr.addWidget(label(disk.model or f"Disk {disk.number}", "h3"))
            hdr.addWidget(Chip(human_size(disk.size)))
            hdr.addWidget(Chip(disk.bus))
            if disk.ssd is not None:
                hdr.addWidget(Chip("SSD" if disk.ssd else "HDD"))
            if disk.removable:
                hdr.addWidget(Chip("Removable"))
            hdr.addStretch(1)
            lay.addLayout(hdr)
            lay.addWidget(self._flow(items))
            lay.addWidget(vspacer(14))

        hdr = QHBoxLayout()
        hdr.setSpacing(8)
        hdr.addWidget(icon_label("disc", theme.MUTED, 18))
        hdr.addWidget(label("Disk images", "h3"))
        hdr.addStretch(1)
        lay.addLayout(hdr)
        add = AddCard("Open disk image", ".img  .dd  .raw  .vhd  .iso", "plus")
        add.clicked.connect(self.win.open_image)
        lay.addWidget(self._flow(images, extra=[add]))

        if results:
            lay.addWidget(vspacer(14))
            hdr = QHBoxLayout()
            hdr.setSpacing(8)
            hdr.addWidget(icon_label("clock", theme.MUTED, 18))
            hdr.addWidget(label("Scans in this session", "h3"))
            hdr.addStretch(1)
            lay.addLayout(hdr)
            cards = []
            for res in reversed(results):
                st = res.stats()
                c = DriveCard({"kind": "result"}, res.title,
                              f"{st['files']:,} files · {st['deleted_files']:,} deleted", "search")
                c.clicked.connect(lambda r=res: self.win.show_results(r))
                cards.append(c)
            lay.addWidget(self._flow([], extra=cards))
        lay.addStretch(1)
        lay.addWidget(vspacer(18))
        foot = label(f"{CREDIT}  ·  {COPYRIGHT}", "muted")
        foot.setAlignment(Qt.AlignCenter)
        lay.addWidget(foot)
        self.scroll.setWidget(body)

    def _flow(self, items, extra=()):
        holder = QWidget()
        fl = FlowLayout(holder, 12)
        for spec in items:
            c = DriveCard(**spec)
            self.cards[_key(spec["data"])] = c
            c.clicked.connect(lambda c=c: self.select(c))
            c.double_clicked.connect(lambda c=c: (self.select(c), self.win.quick_scan()))
            fl.addWidget(c)
        for c in extra:
            fl.addWidget(c)
        return holder

    def select(self, card: DriveCard | None, data: dict | None = None, notify: bool = True):
        """Select a card (or, from the Drives panel, just its data)."""
        if self.selected is not None and self.selected is not card:
            try:
                self.selected.set_flag("selected", False)
            except RuntimeError:
                pass
        self.selected = card
        if card is not None:
            card.set_flag("selected", True)
            data = card.data
        d = data
        if d is None:
            return
        if notify:
            self.win.set_current(d, from_home=True)   # calls show_actions
        else:
            self.show_actions(d)

    def card_for(self, d: dict) -> DriveCard | None:
        return self.cards.get(_key(d))

    def show_actions(self, d: dict):
        if self.selected is None or self.selected.data is not d:
            card = self.card_for(d)
            if card is not None and card is not self.selected:
                if self.selected is not None:
                    try:
                        self.selected.set_flag("selected", False)
                    except RuntimeError:
                        pass
                self.selected = card
                card.set_flag("selected", True)
                self.scroll.ensureWidgetVisible(card)
        self.sel_title.setText(d.get("title", ""))
        self.sel_sub.setText(d.get("subtitle", ""))
        fs = d.get("fs")
        self.quick.setEnabledLook(d["kind"] in ("disk", "image") or fs in SUPPORTED_FS)
        warn = []
        if d.get("trim"):
            warn.append("This SSD has TRIM on: Windows asks it to erase deleted data, so files deleted a while "
                        "ago are often unrecoverable. Stop using the drive now for the best chance.")
        if fs == "BitLocker":
            warn.append("This volume is BitLocker-encrypted. Unlock it in Windows first, then scan its drive letter.")
        elif d["kind"] in ("partition", "volume") and fs not in SUPPORTED_FS:
            warn.append(f"Quick scan can't read this file system ({fs or 'unknown or damaged'}). Use Deep scan.")
        if d.get("system"):
            warn.append("This is the Windows drive. Save recovered files to a different drive, like a USB stick.")
        self.sel_warn.setText("\n".join(warn))
        self.sel_warn.setVisible(bool(warn))
        self.actions.show()


# ============================================================================ progress
class ProgressPage(QWidget):
    cancel = Signal()

    def __init__(self) -> None:
        super().__init__()
        lay = QVBoxLayout(self)
        lay.setAlignment(Qt.AlignCenter)
        col = QFrame()
        col.setObjectName("panel")
        col.setFixedWidth(620)
        cl = QVBoxLayout(col)
        cl.setContentsMargins(36, 32, 36, 28)
        cl.setSpacing(12)
        self.icon = icon_label("search", theme.ACCENT, 40)
        cl.addWidget(self.icon, 0, Qt.AlignHCenter)
        self.title = label("", "h2", wrap=True)
        self.title.setAlignment(Qt.AlignCenter)
        cl.addWidget(self.title)
        self.msg = label("", "muted")
        self.msg.setAlignment(Qt.AlignCenter)
        cl.addWidget(self.msg)
        cl.addWidget(vspacer(6))
        self.bar = QProgressBar()
        self.bar.setRange(0, 1000)
        self.bar.setFixedHeight(12)
        cl.addWidget(self.bar)
        self.eta = label("", "muted")
        self.eta.setAlignment(Qt.AlignCenter)
        cl.addWidget(self.eta)
        cl.addWidget(vspacer(6))
        self.btn = QPushButton("Cancel")
        self.btn.setObjectName("danger")
        self.btn.clicked.connect(self.cancel.emit)
        cl.addWidget(self.btn, 0, Qt.AlignHCenter)
        self.tip = label("", "muted", wrap=True)
        self.tip.setAlignment(Qt.AlignCenter)
        cl.addWidget(self.tip)
        lay.addWidget(col)
        self.t0 = 0.0
        self.frac = 0.0
        self.timer = QTimer(self, interval=500, timeout=self._tick)

    def start(self, title: str, icon: str, tip: str = ""):
        self.title.setText(title)
        self.icon.setPixmap(theme.pixmap(icon, theme.ACCENT, 40))
        self.msg.setText("Starting…")
        self.tip.setText(tip)
        self.tip.setVisible(bool(tip))
        self.bar.setRange(0, 1000)
        self.bar.setValue(0)
        self.eta.setText("")
        self.btn.setEnabled(True)
        self.btn.setText("Cancel")
        self.t0 = time.time()
        self.frac = 0.0
        self.timer.start()

    def update_progress(self, v, m, msg):
        if v < 0:
            self.bar.setRange(0, 0)
        else:
            self.bar.setRange(0, m)
            self.bar.setValue(v)
            self.frac = v / m if m else 0
        self.msg.setText(msg)

    def stopping(self):
        self.btn.setEnabled(False)
        self.btn.setText("Stopping…")

    def _tick(self):
        el = time.time() - self.t0
        txt = f"Elapsed {_fmt_t(el)}"
        if 0.02 < self.frac < 1 and el > 3:
            txt += f"   ·   about {_fmt_t(el / self.frac - el)} left"
        self.eta.setText(txt)

    def stop(self):
        self.timer.stop()


def _fmt_t(s: float) -> str:
    s = int(s)
    return f"{s // 3600}:{s // 60 % 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


# ============================================================================ results
class PreviewPane(QFrame):
    recover_one = Signal(object)

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("previewpane")
        self.setMinimumWidth(250)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 18, 18, 18)
        lay.setSpacing(10)
        self.box = QFrame()
        self.box.setObjectName("thumbbox")
        self.box.setMinimumHeight(140)
        bl = QVBoxLayout(self.box)
        bl.setContentsMargins(8, 8, 8, 8)
        self.stack = QStackedWidget()
        self.img = QLabel(alignment=Qt.AlignCenter)
        self.text = QPlainTextEdit(readOnly=True)
        self.text.setFont(QFont("Consolas", 9))
        self.text.setLineWrapMode(QPlainTextEdit.NoWrap)
        self.text.setStyleSheet("background:transparent; border:none;")
        self.stack.addWidget(self.img)
        self.stack.addWidget(self.text)
        bl.addWidget(self.stack)
        lay.addWidget(self.box, 3)
        self.name = label("", "h3", wrap=True)
        lay.addWidget(self.name)
        self.status = QLabel()
        lay.addWidget(self.status)
        self.grid = QGridLayout()
        self.grid.setHorizontalSpacing(12)
        self.grid.setVerticalSpacing(6)
        lay.addLayout(self.grid)
        lay.addStretch(1)
        row = QHBoxLayout()
        self.hex = QPushButton("Hex view")
        self.hex.setObjectName("ghost")
        self.hex.setCheckable(True)
        self.hex.toggled.connect(lambda *_: self.show_entry(self.entry))
        row.addWidget(self.hex)
        row.addStretch(1)
        self.rec = QPushButton("  Recover this file")
        self.rec.setIcon(theme.icon("download", theme.TEXT, 16))
        self.rec.clicked.connect(lambda: self.entry and self.recover_one.emit(self.entry))
        row.addWidget(self.rec)
        lay.addLayout(row)
        self.entry: FileEntry | None = None
        self.show_entry(None)

    def _props(self, rows):
        while self.grid.count():
            w = self.grid.takeAt(0).widget()
            if w:
                w.hide()
                w.setParent(None)
                w.deleteLater()
        for i, (k, v, color) in enumerate(rows):
            a = label(k, "muted")
            b = label(v, wrap=True)
            b.setTextInteractionFlags(Qt.TextSelectableByMouse)
            if color:
                b.setStyleSheet(f"color:{color}; font-weight:600;")
            self.grid.addWidget(a, i, 0, Qt.AlignTop)
            self.grid.addWidget(b, i, 1)
        self.grid.setColumnStretch(1, 1)

    def _big_icon(self, name):
        self.img.setPixmap(theme.pixmap(name, theme.MUTED, 72, 1.2))
        self.stack.setCurrentIndex(0)

    def show_entry(self, e: FileEntry | None):
        self.entry = e
        self.rec.setEnabled(bool(e and not e.is_dir))
        if e is None:
            self.name.setText("Nothing selected")
            self.status.setText("")
            self._props([("", "Click a file to preview it here.", None)])
            self._big_icon("search")
            return
        self.name.setText(e.name)
        if e.deleted:
            col = CONF_COLORS.get(e.confidence, theme.MUTED)
            self.status.setText(f"<span style='color:{theme.DANGER}'>● Deleted</span>"
                                f"&nbsp;&nbsp;&nbsp;<span style='color:{col}'>Recovery chance: {e.confidence}</span>")
        else:
            self.status.setText(f"<span style='color:{theme.OK}'>● Existing file</span>")
        rows = [("Size", f"{human_size(e.size)}  ({e.size:,} bytes)" if not e.is_dir
                 else f"{len(e.children or [])} items", None),
                ("Modified", e.modified.strftime("%Y-%m-%d %H:%M") if e.modified else "—", None),
                ("Created", e.created.strftime("%Y-%m-%d %H:%M") if e.created else "—", None),
                ("Folder", e.parent.path if e.parent else "/", None)]
        if e.note:
            rows.append(("Notes", e.note, theme.WARN if "damaged" in e.note else None))
        self._props(rows)
        if e.is_dir:
            self._big_icon("folder")
            return
        if not e.size:
            self._big_icon("file")
            return
        try:
            if not self.hex.isChecked() and e.extension in {"jpg", "jpeg", "png", "gif", "bmp", "webp",
                                                            "ico", "tif", "tiff"} and e.size <= 64 << 20:
                img = QImage.fromData(e.read_head(e.size))
                if not img.isNull():
                    pm = QPixmap.fromImage(img)
                    box = QSize(max(120, self.stack.width() - 8), max(120, self.stack.height() - 8))
                    if pm.width() > box.width() or pm.height() > box.height():
                        pm = pm.scaled(box, Qt.KeepAspectRatio, Qt.SmoothTransformation)
                    self.img.setPixmap(pm)
                    self.stack.setCurrentIndex(0)
                    rows.insert(1, ("Dimensions", f"{img.width()} × {img.height()}", None))
                    self._props(rows)
                    return
                rows.append(("Preview", "Image data is damaged or overwritten", theme.DANGER))
                self._props(rows)
                self._big_icon("image")
                return
            head = e.read_head(32 << 10)
            if not self.hex.isChecked() and _looks_text(head):
                self.text.setPlainText(head.decode("utf-8", "replace"))
                self.stack.setCurrentIndex(1)
                return
            if not self.hex.isChecked():
                self._big_icon(GROUP_ICONS.get(type_group(e), "file"))
                return
            self.text.setPlainText(_hexdump(head[:8 << 10]))
            self.stack.setCurrentIndex(1)
        except Exception as exc:  # noqa: BLE001
            rows.append(("Preview", f"failed: {exc}", theme.DANGER))
            self._props(rows)


class ResultsPage(QWidget):
    back = Signal()
    recover = Signal(object, list)  # (ResultsPage, entries)
    view_changed = Signal(bool)

    def __init__(self) -> None:
        super().__init__()
        self.result: ScanResult | None = None
        self.letter: str | None = None
        self.mode: tuple = ("category", "All files")
        self.model = FileTableModel()
        self.folders: FolderModel | None = None

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        # header
        head = QFrame()
        head.setObjectName("topbar")
        hl = QHBoxLayout(head)
        hl.setContentsMargins(16, 10, 16, 10)
        hl.setSpacing(12)
        b = QPushButton("  Drives")
        b.setObjectName("ghost")
        b.setIcon(theme.icon("back", theme.MUTED, 16))
        b.clicked.connect(self.back.emit)
        hl.addWidget(b)
        tcol = QVBoxLayout()
        tcol.setSpacing(0)
        self.title = label("", "h3")
        self.sub = label("", "muted")
        tcol.addWidget(self.title)
        tcol.addWidget(self.sub)
        hl.addLayout(tcol, 1)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search all files…   e.g.  *.jpg  or  report")
        self.search.setClearButtonEnabled(True)
        self.search.addAction(theme.icon("search", theme.MUTED, 16), QLineEdit.LeadingPosition)
        self.search.setMinimumWidth(200); self.search.setMaximumWidth(340)
        self._t = QTimer(self, singleShot=True, interval=250, timeout=self.refresh)
        self.search.textChanged.connect(lambda *_: self._t.start())
        hl.addWidget(self.search)
        seg = QHBoxLayout()
        seg.setSpacing(0)
        self.b_list = QPushButton()
        self.b_grid = QPushButton()
        for btn, ic, tip in ((self.b_list, "list", "Details view"), (self.b_grid, "grid", "Thumbnail view")):
            btn.setObjectName("seg")
            btn.setCheckable(True)
            btn.setIcon(theme.icon(ic, theme.TEXT, 16))
            btn.setToolTip(tip)
            seg.addWidget(btn)
        self.b_list.setStyleSheet("border-top-left-radius:8px; border-bottom-left-radius:8px;")
        self.b_grid.setStyleSheet("border-top-right-radius:8px; border-bottom-right-radius:8px;")
        grp = QButtonGroup(self)
        grp.addButton(self.b_list)
        grp.addButton(self.b_grid)
        self.b_list.setChecked(True)
        self.b_list.clicked.connect(lambda: self.set_view(False))
        self.b_grid.clicked.connect(lambda: self.set_view(True))
        hl.addLayout(seg)
        lay.addWidget(head)

        # sidebar
        side = QFrame()
        side.setObjectName("sidebar")
        side.setMinimumWidth(190)
        sl = QVBoxLayout(side)
        sl.setContentsMargins(10, 14, 10, 10)
        sl.setSpacing(6)
        sl.addWidget(label("  SHOW", "muted"))
        self.nav = QListWidget()
        self.nav.setObjectName("nav")
        self.nav.setIconSize(QSize(18, 18))
        self.nav.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.nav.itemClicked.connect(self._nav_clicked)
        sl.addWidget(self.nav)
        sl.addWidget(vspacer(6))
        sl.addWidget(label("  FOLDERS", "muted"))
        self.tree = QTreeView()
        self.tree.setHeaderHidden(True)
        self.tree.setIndentation(14)
        self.tree.setAnimated(True)
        self.tree.setIconSize(QSize(16, 16))
        sl.addWidget(self.tree, 1)

        # center
        center = QWidget()
        cl = QVBoxLayout(center)
        cl.setContentsMargins(14, 10, 14, 0)
        cl.setSpacing(8)
        fr = QHBoxLayout()
        fr.setSpacing(10)
        self.where = label("", "h3")
        fr.addWidget(self.where)
        fr.addStretch(1)
        self.deleted_only = QCheckBox("Deleted only")
        self.deleted_only.toggled.connect(lambda *_: self.refresh())
        fr.addWidget(self.deleted_only)
        self.hide_empty = QCheckBox("Hide empty files")
        self.hide_empty.setToolTip("Hide 0-byte files (usually temporary files with nothing to recover)")
        self.hide_empty.setChecked(True)
        self.hide_empty.toggled.connect(lambda *_: self.refresh())
        fr.addWidget(self.hide_empty)
        self.conf = QComboBox()
        self.conf.addItems(["Any recovery chance", "Good or fair chance", "Good chance only"])
        self.conf.currentIndexChanged.connect(lambda *_: self.refresh())
        fr.addWidget(self.conf)
        self.size = QComboBox()
        self.size.addItems(["Any size", "Larger than 10 KB", "Larger than 100 KB", "Larger than 1 MB",
                            "Larger than 10 MB"])
        self.size.currentIndexChanged.connect(lambda *_: self.refresh())
        fr.addWidget(self.size)
        cl.addLayout(fr)

        self.views = QStackedWidget()
        self.table = QTableView()
        self.table.setModel(self.model)
        self.table.setSortingEnabled(True)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.setWordWrap(False)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(30)
        self.table.setIconSize(QSize(16, 16))
        hh = self.table.horizontalHeader()
        hh.setHighlightSections(False)
        hh.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        hh.setSortIndicator(0, Qt.AscendingOrder)
        for col, w in enumerate((300, 90, 80, 120, 130, 130, 70, 240, 260)):
            self.table.setColumnWidth(col, w)
        self.table.doubleClicked.connect(self._activate)
        self.grid = QListView()
        self.grid.setObjectName("grid")
        self.grid.setModel(self.model)
        self.grid.setViewMode(QListView.IconMode)
        self.grid.setResizeMode(QListView.Adjust)
        self.grid.setMovement(QListView.Static)
        self.grid.setUniformItemSizes(True)
        self.grid.setIconSize(QSize(THUMB, THUMB))
        self.grid.setGridSize(QSize(THUMB + 34, THUMB + 54))
        self.grid.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.grid.setTextElideMode(Qt.ElideMiddle)
        self.grid.setWordWrap(False)
        self.grid.doubleClicked.connect(self._activate)
        self.empty = QLabel(alignment=Qt.AlignCenter)
        self.empty.setStyleSheet(f"color:{theme.MUTED}; font-size:11pt;")
        for w in (self.table, self.grid, self.empty):
            self.views.addWidget(w)
        cl.addWidget(self.views, 1)
        for v in (self.table, self.grid):
            v.selectionModel().currentChanged.connect(self._current_changed)

        self.preview = PreviewPane()
        self.preview.recover_one.connect(lambda e: self.recover.emit(self, [e]))

        split = QSplitter()
        split.setHandleWidth(1)
        split.addWidget(side)
        split.addWidget(center)
        split.addWidget(self.preview)
        split.setStretchFactor(1, 1)
        split.setCollapsible(1, False)
        split.setSizes([220, 760, 300])
        lay.addWidget(split, 1)

        # bottom bar
        bar = QFrame()
        bar.setObjectName("bottombar")
        bl = QHBoxLayout(bar)
        bl.setContentsMargins(18, 10, 18, 10)
        bl.setSpacing(12)
        self.all = QCheckBox("Select all shown")
        self.all.clicked.connect(self._select_all)
        bl.addWidget(self.all)
        self.info = label("", "muted")
        bl.addWidget(self.info, 1)
        self.clear = QPushButton("Clear selection")
        self.clear.setObjectName("ghost")
        self.clear.clicked.connect(self._clear)
        bl.addWidget(self.clear)
        self.rec_btn = QPushButton("Recover")
        self.rec_btn.setObjectName("primary")
        self.rec_btn.setIcon(theme.icon("download", theme.ACCENT_TEXT, 16))
        self.rec_btn.setMinimumWidth(210)
        self.rec_btn.clicked.connect(self._recover_clicked)
        bl.addWidget(self.rec_btn)
        lay.addWidget(bar)

        self.model.dataChanged.connect(lambda *_: self._update_bar())
        for v in (self.table, self.grid):
            v.setContextMenuPolicy(Qt.CustomContextMenu)
            v.customContextMenuRequested.connect(lambda pos, v=v: self._context_menu(v, pos))
        self.tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._tree_menu)
        QShortcut(QKeySequence(Qt.Key_Space), self.table, self._toggle_selected)
        QShortcut(QKeySequence(Qt.Key_Space), self.grid, self._toggle_selected)

    # ------------------------------------------------------------------ load
    def load(self, res: ScanResult, letter: str | None):
        self.result, self.letter = res, letter
        self.model.marked.clear()
        self.search.blockSignals(True)
        self.search.clear()
        self.search.blockSignals(False)
        st = res.stats()
        self.title.setText(res.title)
        info = " · ".join(v for k, v in res.info.items() if k in ("File system", "Method", "Volume label") and v)
        self.sub.setText(f"{st['files']:,} files  ·  {st['deleted_files']:,} deleted  ·  {info}"
                         + ("   ⚠ " + "; ".join(res.warnings) if res.warnings else ""))
        self.folders = FolderModel(res.root, "All folders" if res.fs_type not in ("Carved", "Deep")
                                   else "Everything found")
        self.tree.setModel(self.folders)
        self.tree.expand(self.folders.index(0, 0))
        self.tree.selectionModel().currentChanged.connect(self._folder_clicked)
        self.nav.clear()
        counts = category_counts(res.root)
        for name in ["All files", "Deleted files", *TYPE_GROUPS, "Other"]:
            n, size = counts[name]
            if n == 0 and name not in ("All files", "Deleted files"):
                continue
            it = QListWidgetItem(theme.icon(theme.CATEGORY_ICONS.get(name, "file"),
                                            theme.DANGER if name == "Deleted files" else theme.TEXT, 18),
                                 f"  {name}")
            it.setData(Qt.UserRole, name)
            it.setData(Qt.UserRole + 1, n)
            it.setToolTip(f"{n:,} files · {human_size(size)}")
            self.nav.addItem(it)
            it.setText(f"  {name}  ·  {n:,}")
        self.nav.setFixedHeight(self.nav.count() * 38 + 8)
        start = "Deleted files" if counts["Deleted files"][0] else "All files"
        for i in range(self.nav.count()):
            if self.nav.item(i).data(Qt.UserRole) == start:
                self.nav.setCurrentRow(i)
        self.mode = ("category", start)
        self.preview.show_entry(None)
        self.set_view(res.fs_type in ("Carved", "Deep") and counts["Images"][0] > counts["All files"][0] // 3)
        self.refresh()

    # ------------------------------------------------------------------ interactions
    def set_view(self, grid: bool):
        self.model.grid_mode = grid
        (self.b_grid if grid else self.b_list).setChecked(True)
        self.model.layoutChanged.emit()
        self._show_view()
        self.view_changed.emit(grid)

    def focus_search(self):
        self.search.setFocus()
        self.search.selectAll()

    def _selected_entries(self, view) -> list[FileEntry]:
        rows = sorted({i.row() for i in view.selectionModel().selectedIndexes()})
        return [self.model.rows[r] for r in rows if r < len(self.model.rows)]

    def _context_menu(self, view, pos):
        ix = view.indexAt(pos)
        if ix.isValid() and not view.selectionModel().isSelected(ix):
            view.selectionModel().select(ix, view.selectionModel().ClearAndSelect | view.selectionModel().Rows)
            view.setCurrentIndex(ix)
        sel = self._selected_entries(view)
        files = [e for e in sel if not e.is_dir]
        m = QMenu(self)
        if sel:
            n = len(files)
            if files:
                m.addAction(theme.icon("download"), f"Recover {n:,} file{'s' if n != 1 else ''}…",
                            lambda: self.recover.emit(self, files))
            dirs = [e for e in sel if e.is_dir]
            if dirs:
                m.addAction(theme.icon("download"), "Recover folder with everything inside…",
                            lambda: self.recover.emit(self, dirs))
            m.addSeparator()
            if files:
                on = not all(id(e) in self.model.marked for e in files)
                m.addAction(theme.icon("check"), "Tick" if on else "Untick",
                            lambda: (self.model.set_marked(files, on), self._update_bar()))
            if len(sel) == 1 and sel[0].is_dir:
                m.addAction(theme.icon("folder"), "Open folder", lambda: self._activate(ix))
            if len(sel) == 1 and not sel[0].is_dir and sel[0].parent is not None:
                m.addAction(theme.icon("folder"), "Show in folder tree", lambda: self._reveal(sel[0]))
            m.addSeparator()
            m.addAction("Copy name", lambda: QApplication.clipboard().setText("\n".join(e.name for e in sel)))
            m.addAction("Copy path", lambda: QApplication.clipboard().setText("\n".join(e.path for e in sel)))
            m.addSeparator()
        m.addAction("Tick all shown", lambda: self._select_all(True))
        m.addAction("Clear ticks", self._clear)
        m.exec(view.viewport().mapToGlobal(pos))

    def _reveal(self, e: FileEntry):
        ix = self.folders.index_of(e.parent)
        if not ix.isValid():
            return
        self.tree.setCurrentIndex(ix)
        self.tree.scrollTo(ix)
        if e in self.model.rows:
            r = self.model.rows.index(e)
            view = self.grid if self.model.grid_mode else self.table
            view.setCurrentIndex(self.model.index(r, 0))
            view.scrollTo(self.model.index(r, 0))

    def _tree_menu(self, pos):
        ix = self.tree.indexAt(pos)
        if not ix.isValid():
            return
        d = self.folders.entry(ix)
        files = [e for e in d.walk() if not e.is_dir]
        m = QMenu(self)
        a = m.addAction(theme.icon("download"), f"Recover this folder ({len(files):,} files)…",
                        lambda: self.recover.emit(self, [d]))
        a.setEnabled(bool(files))
        dels = [e for e in files if e.deleted and e.size > 0]
        a = m.addAction(theme.icon("trash"), f"Recover deleted files in it ({len(dels):,})…",
                        lambda: self.recover.emit(self, dels))
        a.setEnabled(bool(dels))
        m.addSeparator()
        m.addAction("Copy path", lambda: QApplication.clipboard().setText(d.path))
        m.exec(self.tree.viewport().mapToGlobal(pos))

    def export_csv(self, path: str) -> int:
        """Write the rows currently shown (all columns) to a CSV file."""
        import csv
        n = 0
        with open(path, "w", newline="", encoding="utf-8-sig") as fh:
            w = csv.writer(fh)
            w.writerow(["Path", "Name", "Folder", "Size (bytes)", "Deleted", "Recovery chance", "Modified",
                        "Created", "Type", "Record", "Notes"])
            for e in self.model.rows:
                if e.is_dir:
                    continue
                w.writerow([e.path, e.name, e.parent.path if e.parent else "", e.size,
                            "yes" if e.deleted else "no", e.confidence or "",
                            e.modified.isoformat(sep=" ") if e.modified else "",
                            e.created.isoformat(sep=" ") if e.created else "", e.extension,
                            e.record_id if e.record_id is not None else "", e.note or ""])
                n += 1
        return n

    def _show_view(self):
        if not self.model.rows:
            self.views.setCurrentWidget(self.empty)
        else:
            self.views.setCurrentWidget(self.grid if self.model.grid_mode else self.table)

    def _nav_clicked(self, item):
        self.mode = ("category", item.data(Qt.UserRole))
        self.tree.clearSelection()
        self.refresh()

    def _folder_clicked(self, cur, _prev):
        if not cur.isValid():
            return
        self.mode = ("folder", self.folders.entry(cur))
        self.nav.clearSelection()
        self.refresh()

    def _activate(self, index):
        e = self.model.rows[index.row()]
        if e.is_dir:
            ix = self.folders.index_of(e)
            if ix.isValid():
                self.tree.setCurrentIndex(ix)
                self.tree.scrollTo(ix)

    def _current_changed(self, cur, _prev):
        if cur.isValid() and cur.row() < len(self.model.rows):
            self.preview.show_entry(self.model.rows[cur.row()])

    def _toggle_selected(self):
        view = self.grid if self.model.grid_mode else self.table
        rows = sorted({i.row() for i in view.selectionModel().selectedIndexes()})
        es = [self.model.rows[r] for r in rows if not self.model.rows[r].is_dir]
        if es:
            self.model.set_marked(es, not all(id(e) in self.model.marked for e in es))

    def _select_all(self, on):
        self.model.set_marked([e for e in self.model.rows if not e.is_dir], on)
        self._update_bar()

    def _clear(self):
        self.model.set_marked(list(self.model.marked.values()), False)
        self._update_bar()

    def refresh(self):
        if not self.result:
            return
        root = self.result.root
        text = self.search.text().strip()
        kind, val = self.mode
        if text:
            pool = (e for e in root.walk() if not e.is_dir)
            where = f"Search results for “{text}”"
        elif kind == "category":
            pool = (e for e in root.walk() if not e.is_dir and (
                val == "All files" or (val == "Deleted files" and e.deleted) or type_group(e) == val))
            where = val
        else:
            pool = iter(val.children or [])
            where = val.path if val is not root else "All folders"
        sizes = [0, 10 << 10, 100 << 10, 1 << 20, 10 << 20]
        conf = ["Any", "Good or fair", "Good"][self.conf.currentIndex()]
        min_size = sizes[self.size.currentIndex()] or (1 if self.hide_empty.isChecked() else 0)
        rows = list(filter_entries(pool, text, "All", self.deleted_only.isChecked(), conf, min_size))
        self.model.set_rows(rows)
        self.where.setText(where)
        self.empty.setText("No files here match.\nTry another category, or clear the filters above.")
        self._show_view()
        self._update_bar()

    def _update_bar(self):
        files = [e for e in self.model.rows if not e.is_dir]
        marked = list(self.model.marked.values())
        shown = f"{len(files):,} files shown ({human_size(sum(e.size for e in files))})"
        if marked:
            self.info.setText(f"<b style='color:{theme.TEXT}'>{len(marked):,} selected</b> "
                              f"({human_size(sum(e.size for e in marked))})   ·   {shown}")
            self.rec_btn.setText(f"  Recover {len(marked):,} file{'s' if len(marked) != 1 else ''}")
        else:
            self.info.setText(f"{shown}   ·   tick files to pick them, or recover everything shown")
            self.rec_btn.setText(f"  Recover all {len(files):,} shown")
        self.rec_btn.setEnabled(bool(marked or files))
        self.clear.setVisible(bool(marked))
        self.all.blockSignals(True)
        self.all.setChecked(bool(files) and all(id(e) in self.model.marked for e in files))
        self.all.blockSignals(False)

    def _recover_clicked(self):
        marked = list(self.model.marked.values())
        entries = marked or [e for e in self.model.rows if not e.is_dir]
        if entries:
            self.recover.emit(self, entries)


def _looks_text(b: bytes) -> bool:
    if not b:
        return False
    sample = b[:4096]
    if b"\0" in sample:
        return False
    try:
        sample.decode("utf-8")
        return True
    except UnicodeDecodeError as exc:
        return exc.start > len(sample) - 4


def _hexdump(b: bytes) -> str:
    out = []
    for i in range(0, len(b), 16):
        row = b[i:i + 16]
        out.append(f"{i:08X}  {' '.join(f'{x:02X}' for x in row):<48}  "
                   + "".join(chr(x) if 32 <= x < 127 else "." for x in row))
    return "\n".join(out)


# ============================================================================ dialogs
class Dialog(QDialog):
    def __init__(self, parent, title: str, icon: str = "info", width: int = 520) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumWidth(width)
        self.lay = QVBoxLayout(self)
        self.lay.setContentsMargins(26, 24, 26, 22)
        self.lay.setSpacing(12)
        h = QHBoxLayout()
        h.setSpacing(12)
        h.addWidget(icon_label(icon, theme.ACCENT, 26))
        h.addWidget(label(title, "h2"), 1)
        self.lay.addLayout(h)

    def buttons(self, ok_text: str | None, cancel_text: str = "Cancel"):
        row = QHBoxLayout()
        row.addStretch(1)
        c = QPushButton(cancel_text)
        c.clicked.connect(self.reject)
        row.addWidget(c)
        ok = None
        if ok_text:
            ok = QPushButton(ok_text)
            ok.setObjectName("primary")
            ok.setDefault(True)
            ok.clicked.connect(self.accept)
            row.addWidget(ok)
        self.lay.addSpacing(6)
        self.lay.addLayout(row)
        return ok


class RecoverDialog(Dialog):
    def __init__(self, parent, files: list[FileEntry], source_letter: str | None) -> None:
        total = sum(f.size for f in files)
        super().__init__(parent, f"Recover {len(files):,} file{'s' if len(files) != 1 else ''}", "download", 560)
        self.letter = source_letter
        dl = [f for f in files if f.deleted]
        good = sum(f.confidence == GOOD for f in dl)
        fair = sum(f.confidence == FAIR for f in dl)
        poor = sum(f.confidence == POOR for f in dl)
        s = f"{human_size(total)} in total."
        if dl:
            s += (f"&nbsp; Recovery chance: <span style='color:{theme.OK}'>{good} good</span>, "
                  f"<span style='color:{theme.WARN}'>{fair} fair</span>, "
                  f"<span style='color:{theme.DANGER}'>{poor} poor</span>.")
        self.lay.addWidget(label(s, "muted", wrap=True))
        self.lay.addWidget(label("Save to", "h3"))
        row = QHBoxLayout()
        self.dest = QLineEdit()
        self.dest.setPlaceholderText("Choose a folder on a different drive…")
        self.dest.textChanged.connect(self._check)
        row.addWidget(self.dest, 1)
        b = QPushButton("Browse…")
        b.clicked.connect(self._browse)
        row.addWidget(b)
        self.lay.addLayout(row)
        self.warn = label("This folder is on the drive you're recovering from. Saving here can overwrite the "
                          "very files you want back. Pick another drive.", wrap=True)
        self.warn.setStyleSheet(f"color:{theme.DANGER};")
        self.warn.hide()
        self.lay.addWidget(self.warn)
        self.keep = QCheckBox("Keep the original folder structure")
        self.keep.setChecked(True)
        self.lay.addWidget(self.keep)
        self.lay.addWidget(label("A report (CSV + JSON) with every file and its SHA-256 is saved too.", "muted"))
        self.ok = self.buttons("Recover")
        self._check()

    def _browse(self):
        d = QFileDialog.getExistingDirectory(self, "Recover to…", self.dest.text())
        if d:
            self.dest.setText(os.path.normpath(d))

    def _check(self):
        from ..core.recover import same_drive
        d = self.dest.text().strip()
        bad = bool(d) and same_drive(d, self.letter)
        self.warn.setVisible(bad)
        self.ok.setEnabled(bool(d) and not bad)


class DeepScanDialog(Dialog):
    def __init__(self, parent, target: str) -> None:
        super().__init__(parent, "Deep scan", "layers", 560)
        self.lay.addWidget(label(f"<b>{target}</b>"))
        self.lay.addWidget(label("Reads every sector of the drive. Use it after formatting, or when Quick scan "
                                 "finds nothing. On NTFS drives, leftover file records bring files back with "
                                 "their names and folders; everything else is recognised by content "
                                 "(without names).", "muted", wrap=True))
        self.lay.addWidget(label("Look for", "h3"))
        grid = QGridLayout()
        grid.setHorizontalSpacing(18)
        self.checks = {}
        groups = sorted({s.group for s in carver.SIGNATURES})
        for i, g in enumerate(groups):
            exts = sorted({s.ext for s in carver.SIGNATURES if s.group == g})
            cb = QCheckBox(g)
            cb.setToolTip(", ".join(exts))
            cb.setChecked(True)
            self.checks[g] = cb
            grid.addWidget(cb, i // 3, i % 3)
        self.lay.addLayout(grid)
        self.lay.addWidget(label("Options", "h3"))
        self.rebuild = QCheckBox("Rebuild NTFS files with their original names and folders "
                                 "(formatted or damaged drives)")
        self.rebuild.setChecked(True)
        self.lay.addWidget(self.rebuild)
        self.every_byte = QCheckBox("Thorough: check every byte, not just sector starts (much slower)")
        self.lay.addWidget(self.every_byte)
        self.buttons("Start deep scan")

    def types(self) -> set[str]:
        return {g for g, cb in self.checks.items() if cb.isChecked()}


class DoneDialog(Dialog):
    def __init__(self, parent, ok: int, total: int, dest: str, failed: list[str]) -> None:
        super().__init__(parent, "Recovery finished", "check", 520)
        self.lay.addWidget(label(f"<span style='font-size:22pt; font-weight:700; color:{theme.ACCENT}'>"
                                 f"{ok:,}</span>&nbsp; of {total:,} files saved", wrap=True))
        self.lay.addWidget(label(dest, "muted", wrap=True))
        if failed:
            self.lay.addWidget(label(f"{len(failed)} file(s) could not be fully recovered, for example:<br>"
                                     + "<br>".join(failed[:4]), wrap=True))
        btn = self.buttons("Open folder", "Close")
        btn.clicked.connect(lambda: os.startfile(dest))  # noqa: S606


class PlansDialog(Dialog):
    def __init__(self, parent) -> None:
        super().__init__(parent, f"{APP_NAME} is free for everyone", "tag", 660)
        pm = plans()
        self.lay.addWidget(label("Every plan costs 0 and includes every feature.", "muted"))
        row = QHBoxLayout()
        row.setSpacing(12)
        for p in pm.plans:
            card = QFrame()
            card.setObjectName("panel")
            cl = QVBoxLayout(card)
            cl.setContentsMargins(16, 14, 16, 14)
            cl.addWidget(label(p.name + ("   ✓ yours" if p is pm.active else ""), "h3"))
            price = label(pm.price_text(p), "big")
            price.setStyleSheet(f"color:{theme.ACCENT};")
            cl.addWidget(price)
            cl.addWidget(label(p.billing, "muted"))
            cl.addWidget(label(p.description, wrap=True))
            cl.addStretch(1)
            row.addWidget(card)
        self.lay.addLayout(row)
        feats = "".join(f"<div>{'✓' if pm.allows(k) else '✕'}&nbsp; {v}</div>" for k, v in FEATURES.items())
        self.lay.addWidget(label(f"<b>Included</b><br>{feats}", wrap=True))
        self.buttons(None, "Close")


# ============================================================================ main window
class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle(f"{APP_NAME} — Data Recovery")
        self.setWindowIcon(QIcon(LOGO))
        self.resize(1440, 900)
        self.setMinimumSize(1100, 680)
        self.admin = is_admin()
        self.sources: dict[str, BlockSource] = {}
        self.images: list[str] = []
        self.found: dict[str, list[Partition]] = {}
        self.results: list[tuple[ScanResult, str | None]] = []
        self.thread: QThread | None = None
        self.worker: Worker | None = None
        self.return_page = None
        self.current: dict | None = None      # selected drive / partition / image

        self.pages = QStackedWidget()
        self.home = HomePage(self)
        self.progress_page = ProgressPage()
        self.progress_page.cancel.connect(self._cancel)
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.tabs.setTabsClosable(True)
        self.tabs.setMovable(True)
        self.tabs.tabCloseRequested.connect(self._close_tab)
        self.tabs.currentChanged.connect(lambda *_: self._update_actions())
        for p in (self.home, self.progress_page, self.tabs):
            self.pages.addWidget(p)
        self.pages.currentChanged.connect(lambda *_: self._update_actions())
        self.setCentralWidget(self.pages)
        self._build_actions()
        self._build_menus()
        self._build_toolbar()
        self._build_docks()
        self._build_statusbar()
        self.refresh_devices()
        self.log(f"{APP_NAME} {__version__} started" + ("" if self.admin else
                 " (not administrator: drives can't be read, disk images can)"))

    # ------------------------------------------------------------------ desktop shell
    def _act(self, text, icon=None, slot=None, shortcut=None, tip=None, checkable=False):
        a = QAction(text, self)
        if icon:
            a.setIcon(theme.icon(icon, theme.TEXT, 18))
        if slot:
            a.triggered.connect(slot)
        if shortcut:
            a.setShortcut(QKeySequence(shortcut))
        if tip:
            a.setStatusTip(tip)
            a.setToolTip(f"{text.replace('&', '')}  ({shortcut})" if shortcut else tip)
        a.setCheckable(checkable)
        return a

    def _build_actions(self):
        A = self._act
        self.a_open = A("&Open disk image…", "disc", self.open_image, "Ctrl+O", "Open a .img/.dd/.raw/.vhd file")
        self.a_export = A("&Export file list…", "doc", self._export_list, "Ctrl+E",
                          "Save the files shown in this scan as a CSV list")
        self.a_exit = A("E&xit", None, self.close, "Alt+F4")
        self.a_refresh = A("&Refresh drives", "refresh", self.refresh_devices, "F5", "Reload the list of drives")
        self.a_home = A("&Start page", "drive", self.go_home, "Ctrl+H", "Show the drive picker")
        self.a_quick = A("&Quick scan", "zap", self.quick_scan, "Ctrl+1",
                         "Read the file system: deleted files with names and folders")
        self.a_deep = A("&Deep scan…", "layers", self.deep_scan, "Ctrl+2",
                        "Read every sector: formatted / damaged drives")
        self.a_find = A("Find lost &partitions", "map", self.find_partitions, "Ctrl+3",
                        "Search the disk for deleted or lost partitions")
        self.a_image = A("&Back up to image file…", "save", self.create_image, "Ctrl+4",
                         "Copy the whole drive to an image file (do this first on failing drives)")
        self.a_cancel = A("&Cancel task", "x", self._cancel, "Esc", "Stop the running task")
        self.a_recover = A("&Recover selected…", "download", lambda: self._page_call("_recover_clicked"),
                           "Ctrl+R", "Recover the ticked files (or everything shown)")
        self.a_recover_del = A("Recover all &deleted files…", "trash", self._recover_all_deleted, "Ctrl+Shift+R",
                               "Recover every deleted file found in this scan")
        self.a_tick_all = A("&Tick all shown", "check", lambda: self._page_call("_select_all", True), "Ctrl+A")
        self.a_untick = A("&Clear ticks", "x", lambda: self._page_call("_clear"), "Ctrl+Shift+A")
        self.a_find_file = A("&Find files…", "search", lambda: self._page_call("focus_search"), "Ctrl+F")
        self.a_details = A("&Details", "list", lambda: self._page_call("set_view", False), "Ctrl+Shift+1",
                           checkable=True)
        self.a_thumbs = A("&Thumbnails", "grid", lambda: self._page_call("set_view", True), "Ctrl+Shift+2",
                          checkable=True)
        grp = QActionGroup(self)
        grp.addAction(self.a_details)
        grp.addAction(self.a_thumbs)
        self.a_details.setChecked(True)
        self.a_admin = A("Restart as &administrator", "shield", self.restart_admin, None,
                         "Needed to read drives directly")
        self.a_logs = A("Open &logs folder", "folder", lambda: os.startfile(LOG_DIR))  # noqa: S606
        self.a_plans = A("&Plans and pricing", "tag", lambda: PlansDialog(self).exec())
        self.a_keys = A("&Keyboard shortcuts", "info", self._shortcuts, "F1")
        self.a_about = A(f"&About {APP_NAME}", "info", self.about)

    def _build_menus(self):
        mb = self.menuBar()
        m = mb.addMenu("&File")
        m.addActions([self.a_open, self.a_export])
        m.addSeparator()
        m.addAction(self.a_exit)
        m = mb.addMenu("&Scan")
        m.addActions([self.a_quick, self.a_deep])
        m.addSeparator()
        m.addActions([self.a_find, self.a_image])
        m.addSeparator()
        m.addAction(self.a_cancel)
        m = mb.addMenu("&Recover")
        m.addActions([self.a_recover, self.a_recover_del])
        m.addSeparator()
        m.addActions([self.a_tick_all, self.a_untick])
        m = mb.addMenu("&View")
        m.addActions([self.a_home, self.a_refresh])
        m.addSeparator()
        m.addActions([self.a_find_file, self.a_details, self.a_thumbs])
        m.addSeparator()
        self.view_menu = m
        m = mb.addMenu("&Tools")
        if not self.admin:
            m.addAction(self.a_admin)
        m.addAction(self.a_logs)
        m = mb.addMenu("&Help")
        m.addActions([self.a_keys, self.a_plans])
        m.addSeparator()
        m.addAction(self.a_about)

    def _build_toolbar(self):
        tb = QToolBar("Main toolbar")
        tb.setObjectName("maintb")
        tb.setMovable(False)
        tb.setIconSize(QSize(18, 18))
        tb.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        tb.addActions([self.a_home, self.a_refresh, self.a_open])
        tb.addSeparator()
        tb.addActions([self.a_quick, self.a_deep, self.a_find, self.a_image])
        tb.addSeparator()
        tb.addAction(self.a_recover)
        spacer = QWidget()
        spacer.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        tb.addWidget(spacer)
        if not self.admin:
            tb.addAction(self.a_admin)
        self.addToolBar(tb)

    def _build_docks(self):
        self.drives = QTreeWidget()
        self.drives.setHeaderLabels(["Drive", "Size"])
        hdr = self.drives.header()
        hdr.setStretchLastSection(False)
        hdr.setSectionResizeMode(0, QHeaderView.Stretch)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.drives.setMinimumWidth(260)
        self.drives.setIconSize(QSize(16, 16))
        self.drives.setRootIsDecorated(True)
        self.drives.setUniformRowHeights(True)
        self.drives.itemSelectionChanged.connect(self._tree_selected)
        self.drives.itemClicked.connect(lambda *_: self._tree_selected())
        self.drives.itemDoubleClicked.connect(self._tree_activated)
        self.drives.setContextMenuPolicy(Qt.CustomContextMenu)
        self.drives.customContextMenuRequested.connect(self._tree_menu)
        d = QDockWidget("Drives", self)
        d.setObjectName("drivesdock")
        d.setWidget(self.drives)
        d.setFeatures(QDockWidget.DockWidgetMovable | QDockWidget.DockWidgetClosable)
        self.addDockWidget(Qt.LeftDockWidgetArea, d)
        self.drives_dock = d
        self.logview = QPlainTextEdit(readOnly=True)
        self.logview.setMaximumBlockCount(5000)
        self.logview.setFont(QFont("Consolas", 9))
        l = QDockWidget("Activity", self)
        l.setObjectName("logdock")
        l.setWidget(self.logview)
        l.setFeatures(QDockWidget.DockWidgetMovable | QDockWidget.DockWidgetClosable)
        self.addDockWidget(Qt.BottomDockWidgetArea, l)
        self.resizeDocks([d], [340], Qt.Horizontal)
        self.resizeDocks([l], [95], Qt.Vertical)
        self.view_menu.addAction(d.toggleViewAction())
        self.view_menu.addAction(l.toggleViewAction())

    def _build_statusbar(self):
        sb = self.statusBar()
        self.sb_msg = QLabel("Ready")
        sb.addWidget(self.sb_msg, 1)
        self.sb_prog = QProgressBar()
        self.sb_prog.setRange(0, 1000)
        self.sb_prog.setFixedWidth(180)
        self.sb_prog.setFixedHeight(10)
        self.sb_prog.hide()
        sb.addPermanentWidget(self.sb_prog)
        self.sb_target = QLabel("")
        self.sb_target.setObjectName("muted")
        sb.addPermanentWidget(self.sb_target)
        cred = QLabel(f"{APP_NAME} by {OWNER}")
        cred.setObjectName("muted")
        cred.setToolTip(f"{COPYRIGHT}\nContact: {CONTACT}")
        sb.addPermanentWidget(cred)
        adm = QLabel(("●  Administrator" if self.admin else "●  Limited (not administrator)"))
        adm.setStyleSheet(f"color:{theme.OK if self.admin else theme.WARN}; padding: 0 8px;")
        sb.addPermanentWidget(adm)

    def log(self, msg: str):
        import logging
        logging.info(msg)
        self.logview.appendPlainText(time.strftime("%H:%M:%S  ") + msg)
        self.sb_msg.setText(msg)

    def _page(self) -> "ResultsPage | None":
        w = self.tabs.currentWidget() if self.pages.currentWidget() is self.tabs else None
        return w if isinstance(w, ResultsPage) else None

    def _page_call(self, name, *args):
        p = self._page()
        if p is not None:
            getattr(p, name)(*args)

    def _update_actions(self):
        busy = self.thread is not None
        has_target = self.current is not None
        page = self._page()
        for a in (self.a_quick, self.a_deep, self.a_find, self.a_image):
            a.setEnabled(has_target and not busy)
        self.a_cancel.setEnabled(busy)
        self.a_refresh.setEnabled(not busy)
        for a in (self.a_recover, self.a_recover_del, self.a_tick_all, self.a_untick, self.a_find_file,
                  self.a_details, self.a_thumbs, self.a_export):
            a.setEnabled(page is not None and not busy)
        if page is not None:
            (self.a_thumbs if page.model.grid_mode else self.a_details).setChecked(True)
        if has_target:
            fs = self.current.get("fs")
            self.a_quick.setEnabled(not busy and (self.current["kind"] in ("disk", "image") or fs in SUPPORTED_FS))
            self.sb_target.setText(f"Selected: {self.current.get('title', '')}   ")

    def set_current(self, data: dict, from_home: bool = False):
        self.current = data
        if from_home:
            # mirror the choice in the Drives panel
            self.drives.blockSignals(True)
            it = self._tree_items.get(_key(data))
            if it is not None:
                self.drives.setCurrentItem(it)
            self.drives.blockSignals(False)
        self.home.show_actions(data)
        self._update_actions()

    def _tree_selected(self):
        it = self.drives.currentItem()
        d = it.data(0, Qt.UserRole) if it else None
        if not d:
            return
        if d.get("kind") == "result":
            self.show_results(d["result"])
            return
        if self.pages.currentWidget() is not self.home and self.thread is None:
            self.pages.setCurrentWidget(self.home)
        card = self.home.card_for(d)
        self.home.select(card, d, notify=False)
        self.set_current(d)

    def _tree_activated(self, it, _col):
        d = it.data(0, Qt.UserRole)
        if d and d.get("kind") in ("partition", "volume", "disk", "image"):
            self.quick_scan()

    def _tree_menu(self, pos):
        it = self.drives.itemAt(pos)
        d = it.data(0, Qt.UserRole) if it else None
        m = QMenu(self)
        if d and d.get("kind") in ("partition", "volume", "disk", "image"):
            self.drives.setCurrentItem(it)
            m.addActions([self.a_quick, self.a_deep])
            m.addSeparator()
            m.addActions([self.a_find, self.a_image])
            m.addSeparator()
        if d and d.get("kind") == "image":
            m.addAction(theme.icon("x"), "Close image", lambda: self._close_image(d["path"]))
            m.addSeparator()
        m.addActions([self.a_refresh, self.a_open])
        m.exec(self.drives.viewport().mapToGlobal(pos))

    def _close_image(self, path):
        if path in self.images:
            self.images.remove(path)
        src = self.sources.pop(path, None)
        if src:
            src.close()
        self.current = None
        self.refresh_devices()

    def _fill_tree(self, disk_specs, image_specs):
        self.drives.blockSignals(True)
        try:
            self._fill_tree_inner(disk_specs, image_specs)
        finally:
            self.drives.blockSignals(False)

    def _fill_tree_inner(self, disk_specs, image_specs):
        self.drives.clear()
        self._tree_items = {}

        def add(parent, spec, icon):
            d = spec["data"]
            it = QTreeWidgetItem([spec["title"].replace("  ", " "), d.get("size_text", "")])
            it.setIcon(0, theme.icon(icon, theme.ACCENT if d["kind"] != "disk" else theme.MUTED, 16))
            it.setData(0, Qt.UserRole, d)
            it.setToolTip(0, f"{spec['title']}\n{spec.get('subtitle', '')}")
            if any(b[0] == "Lost partition" for b in spec.get("badges") or []):
                it.setForeground(0, QColor(theme.WARN))
            parent.addChild(it)
            self._tree_items[_key(d)] = it
            return it

        for disk, items in disk_specs:
            top = QTreeWidgetItem([disk.model or f"Disk {disk.number}", human_size(disk.size)])
            top.setToolTip(0, f"{disk.model}\n{disk.bus}{' SSD' if disk.ssd else ''} · whole disk")
            top.setIcon(0, theme.icon("drive", theme.TEXT, 16))
            f = top.font(0)
            f.setBold(True)
            top.setFont(0, f)
            whole = next((i for i in items if i["data"]["kind"] == "disk"), None)
            if whole:
                top.setData(0, Qt.UserRole, whole["data"])
                self._tree_items[_key(whole["data"])] = top
            self.drives.addTopLevelItem(top)
            for spec in items:
                if spec["data"]["kind"] != "disk":
                    add(top, spec, "drive")
            top.setExpanded(True)
        if image_specs:
            imgs = QTreeWidgetItem(["Disk images", ""])
            imgs.setIcon(0, theme.icon("disc", theme.TEXT, 16))
            imgs.setFlags(imgs.flags() & ~Qt.ItemIsSelectable)
            self.drives.addTopLevelItem(imgs)
            parent = imgs
            for spec in image_specs:
                if spec["data"]["kind"] == "image":
                    parent = add(imgs, spec, "disc")
                    parent.setExpanded(True)
                else:
                    add(parent, spec, "drive")
            imgs.setExpanded(True)
        if self.results:
            scans = QTreeWidgetItem(["Scans this session", ""])
            scans.setIcon(0, theme.icon("clock", theme.TEXT, 16))
            scans.setFlags(scans.flags() & ~Qt.ItemIsSelectable)
            self.drives.addTopLevelItem(scans)
            for res, _l in self.results:
                st = res.stats()
                it = QTreeWidgetItem([res.title, f"{st['files']:,} files"])
                it.setToolTip(0, f"{res.title}\n{res.fs_type} · {st['deleted_files']:,} deleted")
                it.setIcon(0, theme.icon("search", theme.ACCENT, 16))
                it.setData(0, Qt.UserRole, {"kind": "result", "result": res})
                scans.addChild(it)
            scans.setExpanded(True)
        if self.current is not None:
            it = self._tree_items.get(_key(self.current))
            if it is not None:
                self.drives.setCurrentItem(it)

    def _close_tab(self, i):
        self.tabs.removeTab(i)
        if not self.tabs.count():
            self.go_home()

    def _recover_all_deleted(self):
        p = self._page()
        if p is not None and p.result is not None:
            files = [e for e in p.result.root.walk() if not e.is_dir and e.deleted and e.size > 0]
            if files:
                self.recover_entries(p, files)

    def _export_list(self):
        p = self._page()
        if p is None:
            return
        path, _ = QFileDialog.getSaveFileName(self, "Export file list", "unearth-files.csv", "CSV (*.csv)")
        if path:
            n = p.export_csv(path)
            self.log(f"Exported {n:,} rows to {path}")

    def _shortcuts(self):
        dlg = Dialog(self, "Keyboard shortcuts", "info", 520)
        rows = []
        for a in (self.a_open, self.a_refresh, self.a_home, self.a_quick, self.a_deep, self.a_find, self.a_image,
                  self.a_cancel, self.a_recover, self.a_recover_del, self.a_tick_all, self.a_untick,
                  self.a_find_file, self.a_details, self.a_thumbs, self.a_export):
            rows.append(f"<tr><td style='padding:3px 18px 3px 0'><b>{a.shortcut().toString()}</b></td>"
                        f"<td>{a.text().replace('&', '').rstrip('…')}</td></tr>")
        rows.append("<tr><td style='padding:3px 18px 3px 0'><b>Space</b></td><td>Tick / untick selected files</td></tr>")
        dlg.lay.addWidget(label("<table>" + "".join(rows) + "</table>"))
        dlg.buttons(None, "Close")
        dlg.exec()

    # ------------------------------------------------------------------ devices
    def _source(self, path: str) -> BlockSource:
        src = self.sources.get(path)
        if src is None:
            src = open_source(path)
            self.sources[path] = src
        return src

    def refresh_devices(self):
        if self.thread:
            return
        try:
            disks = list_disks()
        except Exception as exc:  # noqa: BLE001
            disks = []
            print("list_disks failed:", exc, file=sys.stderr)
        sysdrive = os.environ.get("SystemDrive", "C:")[0].upper()
        disk_specs = []
        for d in disks:
            items = []
            trim = bool(d.ssd and d.trim)
            parts = None
            try:
                parts = list_partitions(self._source(d.path))
            except OSError:
                pass
            by_off = {v.disk_offset: v for v in d.volumes if v.disk_offset is not None}
            if parts is not None:
                known = {q.offset for q in parts}
                for p in parts + [p for p in self.found.get(d.path, []) if p.offset not in known]:
                    items.append(self._part_spec(d.path, p, by_off.get(p.offset), trim, sysdrive))
            else:
                for v in d.volumes:
                    used = (1 - v.free / v.size) if v.size else None
                    title = f"{v.letter}:  {v.label or 'Local disk'}"
                    sub = f"{v.filesystem} · {human_size(v.size)}"
                    items.append(dict(data={"kind": "volume", "path": v.path, "letter": v.letter,
                                            "fs": v.filesystem, "title": title, "subtitle": sub, "trim": trim,
                                            "system": v.letter == sysdrive, "size_text": human_size(v.size)},
                                      title=title, subtitle=sub, icon="drive", used=used))
            items.append(dict(data={"kind": "disk", "path": d.path, "title": f"{d.model} — entire disk",
                                    "subtitle": human_size(d.size), "trim": trim,
                                    "size_text": human_size(d.size)},
                              title="Entire disk", subtitle=f"All partitions + free space · {human_size(d.size)}",
                              icon="layers"))
            disk_specs.append((d, items))
        image_specs = []
        for path in self.images:
            src = self._source(path)
            image_specs.append(dict(data={"kind": "image", "path": path, "title": src.name,
                                          "subtitle": human_size(src.size), "size_text": human_size(src.size)},
                                    title=src.name, subtitle=f"Disk image · {human_size(src.size)}", icon="disc"))
            try:
                parts = list_partitions(src)
                known = {q.offset for q in parts}
                for p in parts + [p for p in self.found.get(path, []) if p.offset not in known]:
                    image_specs.append(self._part_spec(path, p, None, False, None, prefix=f"{src.name} › "))
            except OSError:
                pass
        self._last_specs = (disk_specs, image_specs)
        self.home.rebuild(disk_specs, image_specs, [r for r, _l in self.results])
        self._fill_tree(disk_specs, image_specs)
        if self.current is not None:
            card = self.home.card_for(self.current)
            if card is not None:
                self.current = card.data
                self.home.select(card, notify=False)
            else:
                self.current = None
        self.pages.setCurrentWidget(self.home)
        self._update_actions()

    def _part_spec(self, path, p: Partition, v, trim, sysdrive, prefix=""):
        if v is not None:
            title = f"{v.letter}:  {v.label or 'Local disk'}"
            used = (1 - v.free / v.size) if v.size else None
        else:
            title = prefix + (p.label or (p.type_name.split(" (")[0] if p.scheme != "Whole" else "Volume")
                              or f"Partition {p.index}")
            used = None
        sub = f"{p.fs or 'Unknown'} · {human_size(p.size)}"
        badges = []
        if p.found_by_search:
            badges.append(("Lost partition", theme.WARN))
        if p.fs == "BitLocker":
            badges.append(("BitLocker", theme.WARN))
        return dict(data={"kind": "partition", "path": path, "part": p, "fs": p.fs,
                          "letter": v.letter if v else None, "title": title, "subtitle": sub, "trim": trim,
                          "system": bool(v and v.letter == sysdrive), "size_text": human_size(p.size)},
                    title=title, subtitle=sub, icon="drive", used=used, badges=badges)

    def open_image(self, path: str | None = None):
        if not path:
            path, _ = QFileDialog.getOpenFileName(self, "Open disk image", "",
                                                  "Disk images (*.img *.dd *.raw *.bin *.iso *.vhd *.001);;"
                                                  "All files (*)")
        if not path:
            return
        try:
            self._source(path)
        except OSError as exc:
            QMessageBox.critical(self, APP_NAME, f"Can't open this image:\n{exc}")
            return
        if path not in self.images:
            self.images.append(path)
        self.refresh_devices()

    def go_home(self):
        self.refresh_devices()

    # ------------------------------------------------------------------ target resolution
    def _target(self):
        d = self.current
        if d is None:
            QMessageBox.information(self, APP_NAME, "Pick a drive, partition or disk image first.")
            return None
        try:
            if d["kind"] == "partition":
                p: Partition = d["part"]
                return partition_source(self._source(d["path"]), p), p.fs, d["title"], d.get("letter")
            if d["kind"] == "volume":
                src = self._source(d["path"])
                return src, detect_fs(src.read(0, 512)), d["title"], d.get("letter")
            return self._source(d["path"]), None, d["title"], None
        except OSError as exc:
            if not self.admin:
                self.ask_admin()
            else:
                QMessageBox.critical(self, APP_NAME, f"Can't read this drive:\n{exc}")
            return None

    def ask_admin(self):
        dlg = Dialog(self, "Administrator access needed", "shield", 480)
        dlg.lay.addWidget(label("Windows only lets administrators read drives directly. Restart "
                                f"{APP_NAME} as administrator? (Disk images work without it.)", wrap=True))
        dlg.buttons("Restart as administrator")
        if dlg.exec() == QDialog.Accepted:
            self.restart_admin()

    # ------------------------------------------------------------------ actions
    def quick_scan(self):
        t = self._target()
        if not t:
            return
        src, fs, title, letter = t
        from ..fs import scan_volume
        if fs is None:
            parts = [p for p in list_partitions(src) if p.fs in SUPPORTED_FS]
            if not parts:
                QMessageBox.information(self, APP_NAME, "No readable file system here. Try Deep scan, or "
                                        "More tools › Find lost partitions.")
                return

            def job(progress, cancel):
                out, errs = [], []
                for p in parts:
                    try:
                        out.append(scan_volume(partition_source(src, p), p.fs, f"{title} › {p.title()}",
                                               progress, cancel))
                    except (ValueError, OSError) as exc:
                        errs.append(str(exc))
                if not out:
                    raise RuntimeError("; ".join(errs) or "nothing readable")
                return out

            def done(res):
                for r in res:
                    self.results.append((r, None))
                self.show_results(res[0])
            self._run(job, done, f"Scanning {title}", "zap")
            return
        if fs not in SUPPORTED_FS:
            QMessageBox.information(self, APP_NAME, "Quick scan can't read this file system. Use Deep scan.")
            return
        self._run(lambda progress, cancel: scan_volume(src, fs, title, progress, cancel),
                  lambda r: self._show_new(r, letter), f"Scanning {title}", "zap",
                  "Tip: the fewer changes made to this drive since the files were lost, the better.")

    def deep_scan(self):
        t = self._target()
        if not t:
            return
        src, _fs, title, letter = t
        dlg = DeepScanDialog(self, f"{title}  ·  {human_size(src.size)}")
        if dlg.exec() != QDialog.Accepted:
            return
        types, align = dlg.types(), 1 if dlg.every_byte.isChecked() else 512
        rebuild = dlg.rebuild.isChecked()
        from ..core.deepscan import deep_scan
        self._run(lambda progress, cancel: deep_scan(src, f"{title} › Deep scan", progress, cancel,
                                                     types=types, align=align, rebuild_ntfs=rebuild),
                  lambda r: self._show_new(r, letter), f"Deep scanning {title}", "layers",
                  "Deep scan reads the whole drive, so it can take a while on large disks.")

    def find_partitions(self):
        if self.current is None:
            return
        card_data = self.current
        path = card_data["path"]
        try:
            src = self._source(path)
        except OSError:
            if not self.admin:
                self.ask_admin()
            return

        def done(found):
            try:
                known = {p.offset for p in list_partitions(src)}
            except OSError:
                known = set()
            new = [p for p in found if p.offset not in known]
            self.found[path] = new
            self.refresh_devices()
            QMessageBox.information(self, APP_NAME, f"Found {len(found)} volume(s). {len(new)} of them were "
                                    "missing from the partition table and are now shown as “Lost partition”.")
        self._run(lambda progress, cancel: search_lost_partitions(src, progress, cancel), done,
                  f"Searching {card_data['title']} for lost partitions", "map")

    def create_image(self):
        t = self._target()
        if not t:
            return
        src, _fs, title, letter = t
        path, _ = QFileDialog.getSaveFileName(self, "Save disk image",
                                              "".join(ch for ch in title if ch not in ':\\/*?"<>|') + ".img",
                                              "Raw disk image (*.img)")
        if not path:
            return
        from ..core.recover import same_drive
        if same_drive(path, letter):
            QMessageBox.warning(self, APP_NAME, "Save the image on a different drive than the one being copied.")
            return
        from ..core.imaging import create_image

        def done(m):
            self.go_home()
            QMessageBox.information(self, APP_NAME, f"Image saved:\n{path}\n\nSHA-256: {m['sha256']}\n"
                                    f"Unreadable sectors: {len(m['bad_sectors'])}\n\n"
                                    "Open it with “Open disk image” to recover from the copy.")
        self._run(lambda progress, cancel: create_image(src, path, progress, cancel), done,
                  f"Backing up {title} to an image", "save")

    def recover_entries(self, page: ResultsPage, entries: list[FileEntry]):
        from ..core.recover import collect_files, recover
        files = collect_files(entries)
        if not files:
            return
        dlg = RecoverDialog(self, files, page.letter)
        if dlg.exec() != QDialog.Accepted:
            return
        dest, keep = dlg.dest.text().strip(), dlg.keep.isChecked()

        def done(rep):
            self.pages.setCurrentWidget(self.tabs)
            self.tabs.setCurrentWidget(page)
            self.log(f"Recovered files to {dest}")
            bad = [r.source_path for r in rep if r.status != "ok"]
            DoneDialog(self, len(rep) - len(bad), len(rep), dest, bad).exec()
        self._run(lambda progress, cancel: recover(files, dest, keep, False, progress, cancel), done,
                  f"Recovering {len(files):,} files", "download")

    def _show_new(self, res: ScanResult, letter):
        self.results.append((res, letter))
        self.show_results(res)

    def show_results(self, res: ScanResult):
        for i in range(self.tabs.count()):
            w = self.tabs.widget(i)
            if isinstance(w, ResultsPage) and w.result is res:
                self.tabs.setCurrentIndex(i)
                self.pages.setCurrentWidget(self.tabs)
                return
        letter = next((l for r, l in self.results if r is res), None)
        page = ResultsPage()
        page.back.connect(self.go_home)
        page.recover.connect(self.recover_entries)
        page.view_changed.connect(lambda *_: self._update_actions())
        page.load(res, letter)
        st = res.stats()
        i = self.tabs.addTab(page, theme.icon("search", theme.ACCENT, 16), res.title)
        self.tabs.setTabToolTip(i, f"{st['files']:,} files, {st['deleted_files']:,} deleted")
        self.tabs.setCurrentIndex(i)
        self.pages.setCurrentWidget(self.tabs)
        self.log(f"{res.title}: {st['files']:,} files found, {st['deleted_files']:,} deleted")
        self._fill_tree(*self._last_specs) if hasattr(self, "_last_specs") else None

    def restart_admin(self):
        args, cwd = (["gui"], os.path.dirname(sys.executable)) if FROZEN else (["-m", "unearth", "gui"], ROOT_DIR)
        if relaunch_as_admin(args, cwd):
            QApplication.quit()
        else:
            QMessageBox.warning(self, APP_NAME, "Windows did not start Unearth as administrator "
                                "(the prompt may have been declined).")

    def about(self):
        dlg = Dialog(self, f"{APP_NAME} {__version__}", "info", 500)
        dlg.lay.addWidget(label("Free data recovery for everyone.<br><br>"
                                "Reads NTFS, FAT12/16/32 and exFAT (existing and deleted files), finds lost "
                                "partitions, recognises 20+ file types by content, and backs up failing drives "
                                "to image files.<br><br><b>Unearth never writes to the drive it scans.</b>",
                                wrap=True))
        dlg.lay.addWidget(hline())
        own = label(f"<b>Created and owned by {OWNER}</b><br>Contact: {CONTACT}<br>"
                    f"<span style='color:{theme.MUTED}'>{COPYRIGHT}<br>Free for everyone to use.</span>", wrap=True)
        dlg.lay.addWidget(own)
        dlg.buttons(None, "Close")
        dlg.exec()

    # ------------------------------------------------------------------ worker plumbing
    def _run(self, fn, on_done, title, icon, tip=""):
        if self.thread is not None:
            return
        self.return_page = self.pages.currentWidget()
        self.progress_page.start(title, icon, tip)
        self.pages.setCurrentWidget(self.progress_page)
        self.log(title + "…")
        self.sb_prog.setValue(0)
        self.sb_prog.show()
        self.thread = QThread()
        self.worker = Worker(fn)
        self.worker.moveToThread(self.thread)
        self.thread.started.connect(self.worker.run)
        self.worker.progress.connect(self.progress_page.update_progress)
        self.worker.progress.connect(self._status_progress)
        # Connect to bound methods of this window (not lambdas): Qt then delivers the signal
        # on the GUI thread. A lambda would run on the worker thread and crash the app.
        self._on_done = on_done
        self.worker.done.connect(self._worker_done)
        self.worker.failed.connect(self._failed)
        self.thread.start()
        self._update_actions()

    def _status_progress(self, v, m, msg):
        if v < 0:
            self.sb_prog.setRange(0, 0)
        else:
            self.sb_prog.setRange(0, m)
            self.sb_prog.setValue(v)
        self.sb_msg.setText(msg)

    def _cleanup(self):
        self.sb_prog.hide()
        self.progress_page.stop()
        self.thread.quit()
        self.thread.wait()
        self.thread = self.worker = None
        self._update_actions()

    def _worker_done(self, result):
        on_done = self._on_done
        self._cleanup()
        on_done(result)

    def _failed(self, msg):
        self._cleanup()
        self.pages.setCurrentWidget(self.return_page or self.home)
        self.log(f"Task stopped: {msg}")
        if msg != "Cancelled":
            QMessageBox.warning(self, APP_NAME, msg)

    def _cancel(self):
        if self.worker:
            self.worker.cancel.cancel()
            self.progress_page.stopping()

    def closeEvent(self, ev):
        if self.worker:
            self.worker.cancel.cancel()
            self.thread.quit()
            self.thread.wait(3000)
        for s in self.sources.values():
            s.close()
        super().closeEvent(ev)


# Installed apps can't write to Program Files, so logs go to %LOCALAPPDATA%\Unearth\logs there.
LOG_DIR = (os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), APP_NAME, "logs")
           if FROZEN else os.path.join(ROOT_DIR, "logs"))


def _setup_logging():
    """Write errors and hard crashes to logs/unearth.log (the app has no console)."""
    import faulthandler
    import logging
    os.makedirs(LOG_DIR, exist_ok=True)
    path = os.path.join(LOG_DIR, "unearth.log")
    logging.basicConfig(filename=path, level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s", encoding="utf-8")
    crash = open(os.path.join(LOG_DIR, "crash.log"), "a", encoding="utf-8")
    faulthandler.enable(crash)
    if sys.stderr is None:  # pythonw
        sys.stderr = open(path, "a", encoding="utf-8")
    if sys.stdout is None:
        sys.stdout = sys.stderr
    logging.info("start %s %s admin=%s cwd=%s", APP_NAME, __version__, is_admin(), os.getcwd())

    def hook(etype, value, tb):
        text = "".join(traceback.format_exception(etype, value, tb))
        logging.error("Unhandled error:\n%s", text)
        try:
            QMessageBox.critical(None, APP_NAME, f"Something went wrong:\n\n{value}\n\n"
                                 f"Details were saved to:\n{path}")
        except Exception:  # noqa: BLE001
            pass
    sys.excepthook = hook


def run() -> int:
    _setup_logging()
    if sys.platform == "win32":
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Unearth.DataRecovery")
    app = QApplication.instance() or QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setWindowIcon(QIcon(LOGO))
    theme.apply(app, CHECK)
    w = MainWindow()
    w.show()
    _self_test(app, w)
    return app.exec()


def _self_test(app, w):
    """Build check: UNEARTH_SELFTEST=<image>;<out.png> opens the image, quick-scans its
    first partition, saves a screenshot of the results and exits. Not used normally."""
    spec = os.environ.get("UNEARTH_SELFTEST")
    if not spec:
        return
    image, out = spec.split(";", 1)

    def step1():
        w.open_image(image)
        card = next(c for c in w.home.findChildren(DriveCard) if c.data.get("kind") == "partition")
        w.home.select(card)
        w.quick_scan()
        QTimer.singleShot(200, wait)

    def wait():
        if w.thread is not None:
            QTimer.singleShot(200, wait)
            return
        QTimer.singleShot(800, finish)

    def finish():
        w.grab().save(out)
        logging_info = f"selftest tabs={w.tabs.count()}"
        import logging
        logging.info(logging_info)
        app.quit()
    QTimer.singleShot(1000, step1)


if __name__ == "__main__":
    sys.exit(run())
