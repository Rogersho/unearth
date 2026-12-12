"""Visual theme: colors, stylesheet and a small built-in line-icon set."""
from __future__ import annotations

import os

from functools import lru_cache

from PySide6.QtCore import QByteArray, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPalette, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QApplication

BG = "#f5f7fa"
SURFACE = "#ffffff"
SURFACE2 = "#f1f4f8"
SURFACE3 = "#e6eaf0"
BORDER = "#e1e5ec"
TEXT = "#111827"
MUTED = "#6b7280"
ACCENT = "#0d9488"
ACCENT_DARK = "#0f766e"
ACCENT_TEXT = "#ffffff"
ACCENT_SOFT = "#e6f7f5"
SELECT = "#d5f2ee"
DANGER = "#dc2626"
WARN = "#b45309"
OK = "#15803d"

ICONS = {
    "drive": '<line x1="22" y1="12" x2="2" y2="12"/><path d="M5.45 5.11L2 12v6a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2v-6l-3.45-6.89A2 2 0 0 0 16.76 4H7.24a2 2 0 0 0-1.79 1.11z"/><line x1="6" y1="16" x2="6.01" y2="16"/><line x1="10" y1="16" x2="10.01" y2="16"/>',
    "search": '<circle cx="11" cy="11" r="8"/><line x1="21" y1="21" x2="16.65" y2="16.65"/>',
    "layers": '<polygon points="12 2 2 7 12 12 22 7 12 2"/><polyline points="2 17 12 22 22 17"/><polyline points="2 12 12 17 22 12"/>',
    "grid": '<rect x="3" y="3" width="7" height="7" rx="1"/><rect x="14" y="3" width="7" height="7" rx="1"/><rect x="14" y="14" width="7" height="7" rx="1"/><rect x="3" y="14" width="7" height="7" rx="1"/>',
    "list": '<line x1="8" y1="6" x2="21" y2="6"/><line x1="8" y1="12" x2="21" y2="12"/><line x1="8" y1="18" x2="21" y2="18"/><line x1="3" y1="6" x2="3.01" y2="6"/><line x1="3" y1="12" x2="3.01" y2="12"/><line x1="3" y1="18" x2="3.01" y2="18"/>',
    "download": '<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/>',
    "save": '<path d="M19 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11l5 5v11a2 2 0 0 1-2 2z"/><polyline points="17 21 17 13 7 13 7 21"/><polyline points="7 3 7 8 15 8"/>',
    "folder": '<path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z"/>',
    "file": '<path d="M13 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9z"/><polyline points="13 2 13 9 20 9"/>',
    "image": '<rect x="3" y="3" width="18" height="18" rx="2"/><circle cx="8.5" cy="8.5" r="1.5"/><polyline points="21 15 16 10 5 21"/>',
    "film": '<rect x="2" y="2" width="20" height="20" rx="2.18"/><line x1="7" y1="2" x2="7" y2="22"/><line x1="17" y1="2" x2="17" y2="22"/><line x1="2" y1="12" x2="22" y2="12"/><line x1="2" y1="7" x2="7" y2="7"/><line x1="2" y1="17" x2="7" y2="17"/><line x1="17" y1="17" x2="22" y2="17"/><line x1="17" y1="7" x2="22" y2="7"/>',
    "music": '<path d="M9 18V5l12-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="18" cy="16" r="3"/>',
    "doc": '<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/><line x1="16" y1="13" x2="8" y2="13"/><line x1="16" y1="17" x2="8" y2="17"/>',
    "archive": '<polyline points="21 8 21 21 3 21 3 8"/><rect x="1" y="3" width="22" height="5"/><line x1="10" y1="12" x2="14" y2="12"/>',
    "trash": '<polyline points="3 6 5 6 21 6"/><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/>',
    "back": '<line x1="19" y1="12" x2="5" y2="12"/><polyline points="12 19 5 12 12 5"/>',
    "shield": '<path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/>',
    "database": '<ellipse cx="12" cy="5" rx="9" ry="3"/><path d="M21 12c0 1.66-4 3-9 3s-9-1.34-9-3"/><path d="M3 5v14c0 1.66 4 3 9 3s9-1.34 9-3V5"/>',
    "disc": '<circle cx="12" cy="12" r="10"/><circle cx="12" cy="12" r="3"/>',
    "check": '<path d="M22 11.08V12a10 10 0 1 1-5.93-9.14"/><polyline points="22 4 12 14.01 9 11.01"/>',
    "x": '<line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/>',
    "info": '<circle cx="12" cy="12" r="10"/><line x1="12" y1="16" x2="12" y2="12"/><line x1="12" y1="8" x2="12.01" y2="8"/>',
    "tag": '<path d="M20.59 13.41l-7.17 7.17a2 2 0 0 1-2.83 0L2 12V2h10l8.59 8.59a2 2 0 0 1 0 2.82z"/><line x1="7" y1="7" x2="7.01" y2="7"/>',
    "refresh": '<polyline points="23 4 23 10 17 10"/><polyline points="1 20 1 14 7 14"/><path d="M3.51 9a9 9 0 0 1 14.85-3.36L23 10M1 14l4.64 4.36A9 9 0 0 0 20.49 15"/>',
    "alert": '<path d="M10.29 3.86L1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z"/><line x1="12" y1="9" x2="12" y2="13"/><line x1="12" y1="17" x2="12.01" y2="17"/>',
    "plus": '<line x1="12" y1="5" x2="12" y2="19"/><line x1="5" y1="12" x2="19" y2="12"/>',
    "zap": '<polygon points="13 2 3 14 12 14 11 22 21 10 12 10 13 2"/>',
    "map": '<polygon points="1 6 1 22 8 18 16 22 23 18 23 2 16 6 8 2 1 6"/><line x1="8" y1="2" x2="8" y2="18"/><line x1="16" y1="6" x2="16" y2="22"/>',
    "box": '<path d="M21 16V8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16z"/><polyline points="3.27 6.96 12 12.01 20.73 6.96"/><line x1="12" y1="22.08" x2="12" y2="12"/>',
    "code": '<polyline points="16 18 22 12 16 6"/><polyline points="8 6 2 12 8 18"/>',
    "mail": '<path d="M4 4h16c1.1 0 2 .9 2 2v12c0 1.1-.9 2-2 2H4c-1.1 0-2-.9-2-2V6c0-1.1.9-2 2-2z"/><polyline points="22,6 12,13 2,6"/>',
    "external": '<path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/><polyline points="15 3 21 3 21 9"/><line x1="10" y1="14" x2="21" y2="3"/>',
    "clock": '<circle cx="12" cy="12" r="10"/><polyline points="12 6 12 12 16 14"/>',
}

CATEGORY_ICONS = {"All files": "file", "Deleted files": "trash", "Images": "image", "Videos": "film",
                  "Audio": "music", "Documents": "doc", "Archives": "archive", "Email & DB": "database",
                  "Code": "code", "Other": "box"}


@lru_cache(maxsize=512)
def pixmap(name: str, color: str = TEXT, size: int = 20, stroke: float = 2.0) -> QPixmap:
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="{color}" '
           f'stroke-width="{stroke}" stroke-linecap="round" stroke-linejoin="round">{ICONS[name]}</svg>')
    r = QSvgRenderer(QByteArray(svg.encode()))
    app = QApplication.instance()
    dpr = app.devicePixelRatio() if app else 1.0
    pm = QPixmap(int(size * dpr), int(size * dpr))
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    r.render(p, QRectF(0, 0, size * dpr, size * dpr))
    p.end()
    pm.setDevicePixelRatio(dpr)
    return pm


def icon(name: str, color: str = TEXT, size: int = 20) -> QIcon:
    ic = QIcon(pixmap(name, color, size))
    ic.addPixmap(pixmap(name, MUTED, size), QIcon.Disabled)
    return ic


STYLESHEET = f"""
* {{ font-family: "Segoe UI Variable Text", "Segoe UI", sans-serif; font-size: 10pt; color: {TEXT}; }}
QMainWindow, QWidget#page, QStackedWidget {{ background: {BG}; }}
QToolTip {{ background: {SURFACE}; color: {TEXT}; border: 1px solid {BORDER}; padding: 6px; border-radius: 6px; }}

QLabel#h1 {{ font-size: 22pt; font-weight: 600; }}
QLabel#h2 {{ font-size: 14pt; font-weight: 600; }}
QLabel#h3 {{ font-size: 11pt; font-weight: 600; }}
QLabel#muted, QLabel[muted="true"] {{ color: {MUTED}; }}
QLabel#brand {{ font-size: 15pt; font-weight: 700; }}
QLabel#big {{ font-size: 30pt; font-weight: 700; }}

QFrame#topbar {{ background: {SURFACE}; border-bottom: 1px solid {BORDER}; }}
QFrame#banner {{ background: #fffbeb; border: 1px solid #fcd34d; border-radius: 10px; }}
QFrame#banner QLabel {{ color: #78350f; }}
QFrame#panel, QFrame#card {{ background: {SURFACE}; border: 1px solid {BORDER}; border-radius: 12px; }}
QFrame#card:hover {{ background: {SURFACE}; border-color: #b8c2d0; }}
QFrame#card[selected="true"] {{ background: {ACCENT_SOFT}; border: 2px solid {ACCENT}; }}
QFrame#actioncard {{ background: {SURFACE}; border: 1px solid {BORDER}; border-radius: 12px; }}
QFrame#actioncard:hover {{ border-color: {ACCENT}; background: {ACCENT_SOFT}; }}
QFrame#actioncard[primary="true"] {{ border: 1px solid {ACCENT}; background: {ACCENT_SOFT}; }}
QFrame#bottombar {{ background: {SURFACE}; border-top: 1px solid {BORDER}; }}
QFrame#sidebar {{ background: {SURFACE}; border-right: 1px solid {BORDER}; }}
QFrame#previewpane {{ background: {SURFACE}; border-left: 1px solid {BORDER}; }}
QFrame#thumbbox {{ background: {SURFACE2}; border: 1px solid {BORDER}; border-radius: 10px; }}

QPushButton {{ background: {SURFACE}; border: 1px solid #d3d9e2; border-radius: 8px; padding: 7px 14px; }}
QPushButton:hover {{ background: {SURFACE2}; border-color: #b8c2d0; }}
QPushButton:pressed {{ background: {SURFACE3}; }}
QPushButton:disabled {{ color: #a0a7b4; background: {SURFACE2}; }}
QPushButton#primary {{ background: {ACCENT}; color: {ACCENT_TEXT}; border: none; font-weight: 600; padding: 9px 20px; }}
QPushButton#primary:hover {{ background: {ACCENT_DARK}; }}
QPushButton#primary:disabled {{ background: #a7d8d2; color: #ffffff; }}
QPushButton#ghost {{ background: transparent; border: none; padding: 6px 10px; color: {MUTED}; }}
QPushButton#ghost:hover {{ color: {TEXT}; background: {SURFACE2}; }}
QPushButton#danger {{ background: {SURFACE}; border: 1px solid #f3b4b4; color: {DANGER}; }}
QPushButton#seg {{ border-radius: 0; padding: 6px 10px; background: {SURFACE}; }}
QPushButton#seg:checked {{ background: {ACCENT_SOFT}; border-color: {ACCENT}; }}

QLineEdit, QComboBox {{ background: {SURFACE}; border: 1px solid #d3d9e2; border-radius: 8px; padding: 7px 10px;
                       selection-background-color: {SELECT}; selection-color: {TEXT}; }}
QLineEdit:focus, QComboBox:focus {{ border-color: {ACCENT_DARK}; }}
QComboBox::drop-down {{ border: none; width: 22px; }}
QComboBox QAbstractItemView {{ background: {SURFACE}; border: 1px solid {BORDER}; selection-background-color: {SURFACE3};
                              outline: none; padding: 4px; }}
QCheckBox {{ spacing: 8px; }}
QCheckBox::indicator, QTableView::indicator, QListView::indicator {{ width: 16px; height: 16px; border-radius: 4px;
                       border: 1px solid #9aa3b2; background: {SURFACE}; }}
QCheckBox::indicator:checked, QTableView::indicator:checked, QListView::indicator:checked {{
    background: {ACCENT}; border-color: {ACCENT}; image: url(CHECKMARK); }}

QProgressBar {{ background: {SURFACE3}; border: none; border-radius: 6px; height: 12px; text-align: center; color: transparent; }}
QProgressBar::chunk {{ background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 {ACCENT}, stop:1 #6366f1); border-radius: 6px; }}
QProgressBar#usage {{ height: 6px; border-radius: 3px; }}
QProgressBar#usage::chunk {{ background: #94a3b8; border-radius: 3px; }}

QTableView, QTreeView, QListView, QListWidget {{ background: transparent; border: none; outline: none;
    alternate-background-color: #f8fafc; selection-background-color: {SELECT}; selection-color: {TEXT}; }}
QTableView::item, QTreeView::item, QListWidget::item {{ padding: 4px; border: none; }}
QListWidget#nav::item {{ padding: 8px 10px; border-radius: 8px; margin: 1px 0; }}
QListWidget#nav::item:selected {{ background: {SELECT}; color: {TEXT}; }}
QListWidget#nav::item:hover:!selected {{ background: {SURFACE2}; }}
QTreeView::item:selected {{ background: {SELECT}; color: {TEXT}; border-radius: 6px; }}
QListView#grid::item {{ border-radius: 10px; padding: 6px; margin: 4px; }}
QListView#grid::item:hover {{ background: {SURFACE2}; }}
QListView#grid::item:selected {{ background: {SELECT}; color: {TEXT}; }}
QHeaderView::section {{ background: {SURFACE}; color: {MUTED}; border: none; border-bottom: 1px solid {BORDER};
                       padding: 6px 8px; font-weight: 600; }}
QTableCornerButton::section {{ background: {SURFACE}; border: none; }}

QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: #cbd2dc; border-radius: 4px; min-height: 30px; }}
QScrollBar::handle:vertical:hover {{ background: #a9b3c1; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 2px; }}
QScrollBar::handle:horizontal {{ background: #cbd2dc; border-radius: 4px; min-width: 30px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}
QScrollArea {{ background: transparent; border: none; }}
QSplitter::handle {{ background: {BORDER}; }}
QMenu {{ background: {SURFACE}; border: 1px solid {BORDER}; border-radius: 8px; padding: 4px; }}
QMenu::item {{ padding: 7px 18px; border-radius: 6px; }}
QMenu::item:selected {{ background: {SURFACE2}; }}
QMenu::item:disabled {{ color: #a0a8b4; }}
QMenu::separator {{ height: 1px; background: {BORDER}; margin: 4px 8px; }}
QMenu::icon {{ padding-left: 8px; }}
QMenuBar {{ background: {SURFACE}; border-bottom: 1px solid {BORDER}; padding: 2px 6px; }}
QMenuBar::item {{ padding: 5px 10px; border-radius: 6px; background: transparent; }}
QMenuBar::item:selected {{ background: {SURFACE2}; }}
QToolBar#maintb {{ background: {SURFACE}; border: none; border-bottom: 1px solid {BORDER}; padding: 4px 8px; spacing: 2px; }}
QToolBar::separator {{ background: {BORDER}; width: 1px; margin: 6px 6px; }}
QToolButton {{ background: transparent; border: 1px solid transparent; border-radius: 6px; padding: 5px 8px; color: {TEXT}; }}
QToolButton:hover {{ background: {SURFACE2}; border-color: {BORDER}; }}
QToolButton:pressed, QToolButton:checked {{ background: {SELECT}; }}
QToolButton:disabled {{ color: #a0a8b4; }}
QStatusBar {{ background: {SURFACE}; border-top: 1px solid {BORDER}; color: {MUTED}; }}
QStatusBar::item {{ border: none; }}
QStatusBar QLabel {{ padding: 0 6px; }}
QDockWidget {{ color: {MUTED}; font-weight: 600; titlebar-close-icon: none; }}
QDockWidget::title {{ background: {SURFACE2}; padding: 6px 10px; border-bottom: 1px solid {BORDER}; text-align: left; }}
QDockWidget > QWidget {{ background: {SURFACE}; }}
QTreeWidget {{ background: {SURFACE}; }}
QPlainTextEdit {{ background: {SURFACE}; border: none; color: #374151; }}
QMainWindow::separator {{ background: {BORDER}; width: 1px; height: 1px; }}
QTabWidget::pane {{ border: none; }}
QTabBar {{ background: {SURFACE2}; }}
QTabBar::tab {{ background: {SURFACE2}; color: {MUTED}; padding: 7px 14px; border: none;
               border-right: 1px solid {BORDER}; min-width: 120px; }}
QTabBar::tab:selected {{ background: {SURFACE}; color: {TEXT}; border-top: 2px solid {ACCENT}; }}
QTabBar::tab:hover:!selected {{ background: {SURFACE3}; }}
QTabBar::close-button {{ image: url(CLOSEICON); subcontrol-position: right; border-radius: 4px; padding: 2px; }}
QTabBar::close-button:hover {{ background: {SURFACE3}; }}
QDialog {{ background: {SURFACE}; }}
QMessageBox {{ background: {SURFACE}; }}
"""


def apply(app: QApplication, checkmark_path: str) -> None:
    app.setStyle("Fusion")
    p = QPalette()
    for role, col in ((QPalette.Window, BG), (QPalette.WindowText, TEXT), (QPalette.Base, SURFACE),
                      (QPalette.AlternateBase, "#f8fafc"), (QPalette.Text, TEXT), (QPalette.Button, SURFACE2),
                      (QPalette.ButtonText, TEXT), (QPalette.Highlight, SELECT),
                      (QPalette.HighlightedText, TEXT), (QPalette.ToolTipBase, SURFACE),
                      (QPalette.ToolTipText, TEXT), (QPalette.PlaceholderText, MUTED), (QPalette.Link, ACCENT)):
        p.setColor(role, QColor(col))
    app.setPalette(p)
    f = QFont("Segoe UI", 10)
    app.setFont(f)
    close = os.path.join(os.path.dirname(checkmark_path), "close.svg").replace("\\", "/")
    app.setStyleSheet(STYLESHEET.replace("CHECKMARK", checkmark_path.replace("\\", "/")).replace("CLOSEICON", close))
