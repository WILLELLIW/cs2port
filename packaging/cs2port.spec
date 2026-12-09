# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for standalone Windows distribution of cs2port (CLI + thin GUI)."""

from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

ROOT = Path(SPECPATH).resolve().parent
ENTRY = ROOT / "src" / "cs2port" / "__main__.py"

datas = [
    (str(ROOT / "mappings"), "mappings"),
    (str(ROOT / "src" / "cs2port" / "report" / "templates"), "cs2port/report/templates"),
]
datas += collect_data_files("srctools")

hiddenimports = [
    "cs2port.cli",
    "cs2port.gui",
    "cs2port.gui.app",
    "cs2port.plugins.onnx_pbr",
    "cs2port.plugins.onnx_pbr.enhancer",
    "cs2port.plugins.onnx_pbr.graph_builder",
    "cs2port.plugins.onnx_pbr.model_registry",
    "rich._unicode_data",
]
hiddenimports += collect_submodules("rich._unicode_data")

a = Analysis(
    [str(ENTRY)],
    pathex=[str(ROOT / "src")],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "pytest",
        "mypy",
        "ruff",
        "torch",
        "scipy",
        "matplotlib",
        "IPython",
    ],
    noarchive=False,
)
# Exclude Conda's legacy UCRT forwarder stubs so Windows 10/11 uses its native system UCRT
a.binaries = [
    b
    for b in a.binaries
    if not b[0].lower().startswith("api-ms-win-") and b[0].lower() != "ucrtbase.dll"
]
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="cs2port",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="cs2port",
)
