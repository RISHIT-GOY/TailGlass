# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for building the standalone single-file TailGlass.exe."""

from PyInstaller.utils.hooks import collect_all

datas = [
    ("ui", "ui"),
    ("assets/tailglass.ico", "assets"),
]
binaries = []
hiddenimports = [
    "compression.zstd",
    "engine.__version__",
    "engine.win_fs",
    "engine.archive_io",
    "engine.journal",
    "engine.zip_engine",
    "engine.tar_engine",
    "engine.planner",
    "engine.worker",
]

for pkg in ("webview", "pythonnet", "clr_loader"):
    pkg_datas, pkg_binaries, pkg_hidden = collect_all(pkg)
    datas += pkg_datas
    binaries += pkg_binaries
    hiddenimports += pkg_hidden

a = Analysis(
    ["app.py"],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "unittest", "PIL"],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="TailGlass",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=["assets/tailglass.ico"],
)
