# PyInstaller build spec:  .venv\Scripts\pyinstaller packaging\unearth.spec --noconfirm
import os

ROOT = os.path.abspath(os.path.join(SPECPATH, ".."))

a = Analysis(
    [os.path.join(SPECPATH, "unearth_main.py")],
    pathex=[ROOT],
    datas=[
        (os.path.join(ROOT, "assets"), "assets"),
        (os.path.join(ROOT, "unearth", "licensing", "plans.json"), os.path.join("unearth", "licensing")),
    ],
    hiddenimports=["PySide6.QtSvg"],
    excludes=["tkinter", "pytest", "pyfatfs", "PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets",
              "PySide6.Qt3DCore", "PySide6.QtQuick", "PySide6.QtQml", "PySide6.QtMultimedia",
              "PySide6.QtCharts", "PySide6.QtDataVisualization", "PySide6.QtPdf"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, [],
    exclude_binaries=True,
    name="Unearth",
    icon=os.path.join(ROOT, "assets", "unearth.ico"),
    version=os.path.join(SPECPATH, "version_info.txt"),
    console=False,
    upx=False,
)
coll = COLLECT(exe, a.binaries, a.datas, name="Unearth", upx=False)
