# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller onefile spec for the avakit-core host binary."""
import os
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_submodules

spec_dir = Path(SPECPATH).resolve()
python_dir = spec_dir.parent
bundle_dir = Path(os.environ["AVAKIT_PACKAGE_BUNDLE"]).resolve()
entry = str(python_dir / "avakit" / "__main__.py")

datas = []
for root, _dirs, files in os.walk(bundle_dir):
    for name in sorted(files):
        src = Path(root) / name
        rel_parent = src.parent.relative_to(bundle_dir).as_posix()
        dest = "bundled" if rel_parent == "." else f"bundled/{rel_parent}"
        datas.append((str(src), dest))

binaries = []
hiddenimports = []
for package in ("uvicorn", "websockets", "anyio"):
    try:
        hiddenimports += collect_submodules(package)
    except Exception:
        pass
for package in ("pypdfium2", "pypdfium2_raw"):
    try:
        package_datas, package_binaries, package_hidden = collect_all(package)
        datas += package_datas
        binaries += package_binaries
        hiddenimports += package_hidden
    except Exception:
        pass
hiddenimports += ["PIL.Image", "PIL.PngImagePlugin"]

a = Analysis(
    [entry],
    pathex=[str(python_dir)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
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
    name="avakit-core",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
