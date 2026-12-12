"""Qt models over the FileEntry tree (lazy, so million-file volumes stay responsive)."""
from __future__ import annotations

import fnmatch

from collections import deque

from PySide6.QtCore import QAbstractItemModel, QAbstractTableModel, QModelIndex, QSize, Qt, QTimer
from PySide6.QtGui import QBrush, QColor, QFont, QImage, QPainter, QPixmap

from . import theme

from ..core.model import FAIR, GOOD, POOR, FileEntry, human_size

TYPE_GROUPS = {
    "Images": {"jpg", "jpeg", "png", "gif", "bmp", "webp", "heic", "heif", "avif", "tif", "tiff",
               "raw", "cr2", "cr3", "nef", "arw", "dng", "psd", "svg", "ico", "jp2"},
    "Videos": {"mp4", "mov", "m4v", "avi", "mkv", "webm", "wmv", "flv", "3gp", "3g2", "mts", "m2ts", "mpg", "mpeg"},
    "Audio": {"mp3", "wav", "flac", "aac", "m4a", "ogg", "wma", "opus", "mid", "m4b"},
    "Documents": {"pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx", "odt", "ods", "odp", "rtf",
                  "txt", "csv", "md", "epub", "vsdx", "pages", "numbers", "key"},
    "Archives": {"zip", "rar", "7z", "tar", "gz", "bz2", "xz", "iso", "cab", "jar", "apk"},
    "Email & DB": {"pst", "ost", "eml", "msg", "mbox", "sqlite", "db", "mdb", "accdb"},
    "Code": {"py", "js", "ts", "java", "c", "cpp", "h", "cs", "go", "rs", "php", "html", "css", "json", "xml"},
}

CONF_COLORS = {GOOD: theme.OK, FAIR: theme.WARN, POOR: theme.DANGER}
GROUP_ICONS = {"Images": "image", "Videos": "film", "Audio": "music", "Documents": "doc",
               "Archives": "archive", "Email & DB": "database", "Code": "code", "Other": "file"}
THUMBABLE = {"jpg", "jpeg", "png", "gif", "bmp", "webp", "ico", "tif", "tiff"}
THUMB = 132


def _canvas(pm: QPixmap) -> QPixmap:
    """Center a pixmap on a fixed THUMB x THUMB canvas so grid tiles line up."""
    c = QPixmap(THUMB, THUMB)
    c.fill(Qt.transparent)
    p = QPainter(c)
    w = pm.width() / pm.devicePixelRatio()
    h = pm.height() / pm.devicePixelRatio()
    p.drawPixmap(int((THUMB - w) / 2), int((THUMB - h) / 2), int(w), int(h), pm)
    p.end()
    return c


_placeholders: dict[str, QPixmap] = {}


def placeholder(icon_name: str) -> QPixmap:
    if icon_name not in _placeholders:
        _placeholders[icon_name] = _canvas(theme.pixmap(icon_name, theme.MUTED, 56, 1.4))
    return _placeholders[icon_name]


def type_group(entry: FileEntry) -> str:
    ext = entry.extension
    for g, exts in TYPE_GROUPS.items():
        if ext in exts:
            return g
    return "Other"


class FolderModel(QAbstractItemModel):
    """Folder-only tree. Each node's sub-folder list is computed on first use."""

    def __init__(self, root: FileEntry, title: str) -> None:
        super().__init__()
        self.top = FileEntry(title, is_dir=True)
        self.top.children = [root]
        self.root = root
        self._dirs: dict[int, list[FileEntry]] = {}
        self._parent_of: dict[int, FileEntry] = {id(root): self.top}

    def _subdirs(self, e: FileEntry) -> list[FileEntry]:
        key = id(e)
        lst = self._dirs.get(key)
        if lst is None:
            lst = [c for c in (e.children or []) if c.is_dir]
            for c in lst:
                self._parent_of[id(c)] = e
            self._dirs[key] = lst
        return lst

    def entry(self, index: QModelIndex) -> FileEntry:
        return index.internalPointer() if index.isValid() else self.top

    def index(self, row, column, parent=QModelIndex()):
        p = self.entry(parent)
        kids = self._subdirs(p)
        if 0 <= row < len(kids):
            return self.createIndex(row, column, kids[row])
        return QModelIndex()

    def parent(self, index):
        if not index.isValid():
            return QModelIndex()
        e: FileEntry = index.internalPointer()
        p = self._parent_of.get(id(e))
        if p is None or p is self.top:
            return QModelIndex()
        gp = self._parent_of.get(id(p), self.top)
        row = self._subdirs(gp).index(p)
        return self.createIndex(row, 0, p)

    def rowCount(self, parent=QModelIndex()):
        if parent.column() > 0:
            return 0
        return len(self._subdirs(self.entry(parent)))

    def columnCount(self, parent=QModelIndex()):
        return 1

    def hasChildren(self, parent=QModelIndex()):
        e = self.entry(parent)
        return any(c.is_dir for c in (e.children or []))

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        e: FileEntry = index.internalPointer()
        if role == Qt.DisplayRole:
            return e.name or self.top.name
        if role == Qt.DecorationRole:
            return theme.icon("trash" if e.deleted and e.parent and not e.parent.deleted else "folder",
                              theme.DANGER if e.deleted else theme.MUTED, 16)
        if role == Qt.ForegroundRole and e.deleted:
            return QBrush(QColor(theme.DANGER))
        if role == Qt.FontRole and e.deleted:
            f = QFont()
            f.setItalic(True)
            return f
        return None

    def index_of(self, e: FileEntry) -> QModelIndex:
        if e is self.top:
            return QModelIndex()
        p = self._parent_of.get(id(e))
        if p is None:
            return QModelIndex()
        return self.createIndex(self._subdirs(p).index(e), 0, e)


COLUMNS = ["Name", "Size", "Status", "Recovery chance", "Modified", "Created", "Type", "Folder", "Notes"]


class FileTableModel(QAbstractTableModel):
    """File list shared by the table (details) view and the thumbnail grid."""

    def __init__(self) -> None:
        super().__init__()
        self.rows: list[FileEntry] = []
        self.marked: dict[int, FileEntry] = {}
        self.grid_mode = False
        self._sort = (0, Qt.AscendingOrder)
        self._row_of: dict[int, int] = {}
        self._thumbs: dict[int, QPixmap | None] = {}
        self._queue: deque[FileEntry] = deque()
        self._queued: set[int] = set()
        self._timer = QTimer(interval=15)
        self._timer.timeout.connect(self._load_some)

    # -- rows
    def set_rows(self, rows: list[FileEntry]) -> None:
        self.beginResetModel()
        self.rows = rows
        self._apply_sort()
        self._queue.clear()
        self._queued.clear()
        self.endResetModel()

    def _reindex(self):
        self._row_of = {id(e): i for i, e in enumerate(self.rows)}

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return len(COLUMNS)

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if role == Qt.DisplayRole and orientation == Qt.Horizontal:
            return COLUMNS[section]
        return None

    def flags(self, index):
        f = Qt.ItemIsEnabled | Qt.ItemIsSelectable
        if index.column() == 0:
            f |= Qt.ItemIsUserCheckable
        return f

    # -- thumbnails (loaded a few at a time so scrolling stays smooth)
    def _thumb(self, e: FileEntry):
        key = id(e)
        if key in self._thumbs:
            return self._thumbs[key]
        if key not in self._queued:
            self._queued.add(key)
            self._queue.append(e)
            if not self._timer.isActive():
                self._timer.start()
        return None

    def _load_some(self):
        for _ in range(3):
            if not self._queue:
                self._timer.stop()
                return
            e = self._queue.popleft()
            pm = None
            try:
                img = QImage.fromData(e.read_head(e.size))
                if not img.isNull():
                    pm = _canvas(QPixmap.fromImage(img.scaled(QSize(THUMB, THUMB), Qt.KeepAspectRatio,
                                                              Qt.SmoothTransformation)))
            except Exception:  # noqa: BLE001
                pm = None
            self._thumbs[id(e)] = pm if pm is not None else False
            row = self._row_of.get(id(e))
            if row is not None and row < len(self.rows) and self.rows[row] is e:
                ix = self.index(row, 0)
                self.dataChanged.emit(ix, ix, [Qt.DecorationRole])

    def data(self, index, role=Qt.DisplayRole):
        e = self.rows[index.row()]
        c = index.column()
        if role == Qt.DisplayRole:
            if c == 0:
                return e.name
            if c == 1:
                return "" if e.is_dir else human_size(e.size)
            if c == 2:
                return "Deleted" if e.deleted else "Existing"
            if c == 3:
                return "" if e.is_dir or not e.deleted else e.confidence
            if c == 4:
                return e.modified.strftime("%Y-%m-%d %H:%M") if e.modified else ""
            if c == 5:
                return e.created.strftime("%Y-%m-%d %H:%M") if e.created else ""
            if c == 6:
                return "Folder" if e.is_dir else (e.extension.upper() or "File")
            if c == 7:
                return e.parent.path if e.parent else ""
            if c == 8:
                return e.note
        if role == Qt.DecorationRole and c == 0:
            if e.is_dir:
                if self.grid_mode:
                    return placeholder("folder")
                return theme.icon("folder", theme.DANGER if e.deleted else theme.WARN, 16)
            g = type_group(e)
            if self.grid_mode:
                if e.extension in THUMBABLE and 0 < e.size <= 40 << 20:
                    pm = self._thumb(e)
                    if pm:
                        return pm
                return placeholder(GROUP_ICONS.get(g, "file"))
            return theme.icon(GROUP_ICONS.get(g, "file"), theme.MUTED, 16)
        if role == Qt.CheckStateRole and c == 0:
            return Qt.Checked if id(e) in self.marked else Qt.Unchecked
        if role == Qt.ForegroundRole:
            if c == 3 and e.deleted:
                col = CONF_COLORS.get(e.confidence)
                return QBrush(QColor(col)) if col else None
            if c == 2:
                return QBrush(QColor(theme.DANGER if e.deleted else theme.MUTED))
            if c in (4, 5, 6, 7, 8):
                return QBrush(QColor(theme.MUTED))
        if role == Qt.TextAlignmentRole:
            if self.grid_mode:
                return int(Qt.AlignHCenter | Qt.AlignTop)
            if c == 1:
                return int(Qt.AlignRight | Qt.AlignVCenter)
        if role == Qt.ToolTipRole and c in (0, 8):
            tip = e.path + f"\n{human_size(e.size)}"
            if e.deleted:
                tip += f" · deleted · recovery chance: {e.confidence}"
            return tip + (f"\n{e.note}" if e.note else "")
        return None

    def setData(self, index, value, role=Qt.EditRole):
        if role == Qt.CheckStateRole and index.column() == 0:
            e = self.rows[index.row()]
            self.set_marked([e], Qt.CheckState(value) == Qt.Checked)
            return True
        return False

    def set_marked(self, entries, on: bool):
        for e in entries:
            if on:
                self.marked[id(e)] = e
            else:
                self.marked.pop(id(e), None)
        if self.rows:
            self.dataChanged.emit(self.index(0, 0), self.index(len(self.rows) - 1, 0), [Qt.CheckStateRole])

    def sort(self, column, order=Qt.AscendingOrder):
        self.layoutAboutToBeChanged.emit()
        self._sort = (column, order)
        self._apply_sort()
        self.layoutChanged.emit()

    def _apply_sort(self):
        column, order = self._sort
        keys = {
            0: lambda e: (not e.is_dir, e.name.lower()),
            1: lambda e: e.size,
            2: lambda e: e.deleted,
            3: lambda e: e.confidence,
            4: lambda e: e.modified.timestamp() if e.modified else 0,
            5: lambda e: e.created.timestamp() if e.created else 0,
            6: lambda e: e.extension,
            7: lambda e: e.parent.path if e.parent else "",
            8: lambda e: e.note,
        }
        try:
            self.rows.sort(key=keys[column], reverse=order == Qt.DescendingOrder)
        except TypeError:
            pass
        self._reindex()


def category_counts(root: FileEntry) -> dict[str, tuple[int, int]]:
    """{category: (file count, total bytes)} including 'All files' and 'Deleted files'."""
    out: dict[str, list[int]] = {k: [0, 0] for k in ["All files", "Deleted files", *TYPE_GROUPS, "Other"]}
    for e in root.walk():
        if e.is_dir:
            continue
        for k in ("All files", type_group(e)) + (("Deleted files",) if e.deleted else ()):
            out[k][0] += 1
            out[k][1] += e.size
    return {k: (v[0], v[1]) for k, v in out.items()}


def filter_entries(entries, text: str = "", group: str = "All", deleted_only: bool = False,
                   min_conf: str = "Any", min_size: int = 0):
    text = text.strip().lower()
    pattern = text if any(ch in text for ch in "*?[") else None
    allowed_conf = {"Any": None, "Good": {GOOD}, "Good or fair": {GOOD, FAIR}}.get(min_conf)
    for e in entries:
        if e.is_dir:
            if text or group != "All" or deleted_only:
                continue
            yield e
            continue
        if deleted_only and not e.deleted:
            continue
        if min_size and e.size < min_size:
            continue
        if allowed_conf and e.deleted and e.confidence not in allowed_conf:
            continue
        if group != "All" and type_group(e) != group:
            continue
        if text:
            n = e.name.lower()
            if pattern:
                if not fnmatch.fnmatch(n, pattern):
                    continue
            elif text not in n:
                continue
        yield e
