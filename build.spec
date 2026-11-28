# -*- mode: python ; coding: utf-8 -*-
# Windows'ta derleme:  pyinstaller build.spec   ->  dist\MusavirPostasi.exe
from PyInstaller.utils.hooks import collect_submodules

hiddenimports = (
    collect_submodules("uvicorn")
    + collect_submodules("keyring.backends")
    + ["msal_extensions", "multipart", "python_multipart"]
)

a = Analysis(
    ["run.py"],
    pathex=[],
    datas=[("app/templates", "app/templates"), ("app/static", "app/static")],
    hiddenimports=hiddenimports,
    excludes=["pytest", "httpx", "xlwt"],
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="MusavirPostasi",
    console=False,
    upx=False,
)
