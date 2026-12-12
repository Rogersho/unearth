"""Reusable widgets: flow layout, drive cards, action cards."""
from __future__ import annotations

from PySide6.QtCore import QPoint, QRect, QSize, Qt, Signal
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QLayout, QProgressBar, QSizePolicy,
                               QVBoxLayout, QWidget)

from . import theme


class FlowLayout(QLayout):
    """Lays children left-to-right, wrapping to new rows."""

    def __init__(self, parent=None, spacing: int = 12) -> None:
        super().__init__(parent)
        self._items = []
        self._sp = spacing
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item):
        self._items.append(item)

    def count(self):
        return len(self._items)

    def itemAt(self, i):
        return self._items[i] if 0 <= i < len(self._items) else None

    def takeAt(self, i):
        return self._items.pop(i) if 0 <= i < len(self._items) else None

    def expandingDirections(self):
        return Qt.Orientation(0)

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, w):
        return self._do(QRect(0, 0, w, 0), True)

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self._do(rect, False)

    def sizeHint(self):
        return self.minimumSize()

    def minimumSize(self):
        s = QSize()
        for it in self._items:
            s = s.expandedTo(it.minimumSize())
        return s

    def _do(self, rect, test):
        x, y, line_h = rect.x(), rect.y(), 0
        for it in self._items:
            hint = it.sizeHint()
            nx = x + hint.width() + self._sp
            if nx - self._sp > rect.right() and line_h > 0:
                x = rect.x()
                y += line_h + self._sp
                nx = x + hint.width() + self._sp
                line_h = 0
            if not test:
                it.setGeometry(QRect(QPoint(x, y), hint))
            x = nx
            line_h = max(line_h, hint.height())
        return y + line_h - rect.y()


class ClickableFrame(QFrame):
    clicked = Signal()
    double_clicked = Signal()

    def __init__(self, name: str = "card") -> None:
        super().__init__()
        self.setObjectName(name)
        self.setCursor(Qt.PointingHandCursor)
        self.setAttribute(Qt.WA_StyledBackground, True)

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(e)

    def mouseDoubleClickEvent(self, e):
        self.double_clicked.emit()

    def set_flag(self, name: str, on: bool):
        self.setProperty(name, "true" if on else "false")
        self.style().unpolish(self)
        self.style().polish(self)


def label(text: str = "", obj: str | None = None, wrap: bool = False) -> QLabel:
    lab = QLabel(text)
    if obj:
        lab.setObjectName(obj)
    lab.setWordWrap(wrap)
    return lab


def icon_label(name: str, color: str = theme.TEXT, size: int = 20) -> QLabel:
    lab = QLabel()
    lab.setPixmap(theme.pixmap(name, color, size))
    lab.setFixedSize(size, size)
    return lab


class DriveCard(ClickableFrame):
    def __init__(self, data: dict, title: str, subtitle: str, icon: str = "drive",
                 used: float | None = None, badges: list[tuple[str, str]] | None = None) -> None:
        super().__init__("card")
        self.data = data
        self.setFixedSize(260, 112)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(6)
        top = QHBoxLayout()
        top.setSpacing(10)
        ic = QLabel()
        ic.setPixmap(theme.pixmap(icon, theme.ACCENT, 26))
        ic.setFixedSize(28, 28)
        top.addWidget(ic, 0, Qt.AlignTop)
        tl = QVBoxLayout()
        tl.setSpacing(0)
        t = label(title, "h3")
        t.setToolTip(title)
        t.setMaximumWidth(190)
        t.setText(t.fontMetrics().elidedText(title, Qt.ElideRight, 190))
        tl.addWidget(t)
        s = label(subtitle, "muted")
        s.setText(s.fontMetrics().elidedText(subtitle, Qt.ElideRight, 190))
        s.setToolTip(subtitle)
        tl.addWidget(s)
        top.addLayout(tl, 1)
        lay.addLayout(top)
        lay.addStretch(1)
        if used is not None:
            bar = QProgressBar()
            bar.setObjectName("usage")
            bar.setRange(0, 1000)
            bar.setValue(int(used * 1000))
            bar.setFixedHeight(6)
            lay.addWidget(bar)
        if badges:
            row = QHBoxLayout()
            row.setSpacing(6)
            for text, color in badges:
                b = QLabel(text)
                b.setStyleSheet(f"color:{color}; border:1px solid {color}; border-radius:6px; "
                                "padding:0px 6px; font-size:8pt;")
                row.addWidget(b)
            row.addStretch(1)
            lay.addLayout(row)


class AddCard(ClickableFrame):
    def __init__(self, text: str, sub: str, icon: str = "plus") -> None:
        super().__init__("card")
        self.setFixedSize(260, 112)
        self.setStyleSheet("QFrame#card { border-style: dashed; }")
        lay = QVBoxLayout(self)
        lay.setAlignment(Qt.AlignCenter)
        ic = icon_label(icon, theme.MUTED, 24)
        lay.addWidget(ic, 0, Qt.AlignHCenter)
        lay.addWidget(label(text, "h3"), 0, Qt.AlignHCenter)
        lay.addWidget(label(sub, "muted"), 0, Qt.AlignHCenter)


class ActionCard(ClickableFrame):
    """Big button with icon, title and an explanation."""

    def __init__(self, icon: str, title: str, text: str, primary: bool = False, tag: str = "") -> None:
        super().__init__("actioncard")
        self.set_flag("primary", primary)
        self.setMinimumHeight(96)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(14)
        lay.addWidget(icon_label(icon, theme.ACCENT if primary else theme.TEXT, 28), 0, Qt.AlignTop)
        col = QVBoxLayout()
        col.setSpacing(4)
        head = QHBoxLayout()
        head.addWidget(label(title, "h3"))
        if tag:
            t = QLabel(tag)
            t.setStyleSheet(f"background:{theme.ACCENT}; color:{theme.ACCENT_TEXT}; border-radius:6px; "
                            "padding:1px 7px; font-size:8pt; font-weight:600;")
            head.addWidget(t)
        head.addStretch(1)
        col.addLayout(head)
        col.addWidget(label(text, "muted", wrap=True))
        lay.addLayout(col, 1)
        self.setEnabledLook(True)

    def setEnabledLook(self, on: bool):
        self.setEnabled(on)
        self.setCursor(Qt.PointingHandCursor if on else Qt.ArrowCursor)


class Chip(QLabel):
    def __init__(self, text: str, color: str = theme.MUTED) -> None:
        super().__init__(text)
        self.setStyleSheet(f"background:{theme.SURFACE2}; color:{color}; border:1px solid {theme.BORDER}; "
                           "border-radius:10px; padding:3px 10px;")


def hline() -> QFrame:
    f = QFrame()
    f.setFixedHeight(1)
    f.setStyleSheet(f"background:{theme.BORDER};")
    return f


def vspacer(h: int) -> QWidget:
    w = QWidget()
    w.setFixedHeight(h)
    return w
