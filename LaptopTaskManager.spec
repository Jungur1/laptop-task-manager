# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path

native_binaries = [
    ('vendor/webview/webview.dll', 'webview'),
    ('vendor/webview/WebView2Loader.dll', 'webview'),
]
msvcp140 = Path(r'C:\Windows\System32\msvcp140.dll')
if msvcp140.is_file():
    native_binaries.append((str(msvcp140), '.'))

a = Analysis(
    ['app.pyw'],
    pathex=[],
    binaries=native_binaries,
    datas=[('ui', 'ui'), ('assets', 'assets')],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['webview', 'clr', 'pythonnet', 'clr_loader', 'bottle', 'proxy_tools', 'tkinter', '_tkinter'],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='LaptopTaskManager',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=['assets/app.ico'],
    version='version_info.txt',
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='LaptopTaskManager',
)
