# -*- mode: python ; coding: utf-8 -*-
# Build the desktop app:  pyinstaller --noconfirm Apocrypha.spec
from PyInstaller.utils.hooks import collect_all, collect_submodules

datas = [("cps", "cps"), ("library", "library")]
binaries = []
# The application code is imported by the --server process.
hiddenimports = collect_submodules("cps")

for package in ("flask_babel", "babel", "flask_themes2", "flask_limiter", "limits",
                "apscheduler", "iso639", "webview"):
    found = collect_all(package)
    datas += found[0]
    binaries += found[1]
    hiddenimports += found[2]

a = Analysis(["desktop.py"], pathex=["."], datas=datas, binaries=binaries,
             hiddenimports=hiddenimports)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, exclude_binaries=True, name="Apocrypha", console=False)
coll = COLLECT(exe, a.binaries, a.datas, name="Apocrypha")
app = BUNDLE(coll, name="Apocrypha.app", bundle_identifier="io.github.bakuretsubaka.apocrypha",
             info_plist={
                 "NSHighResolutionCapable": True,
                 # The window loads the app's own engine over http on 127.0.0.1.
                 "NSAppTransportSecurity": {"NSAllowsLocalNetworking": True},
             })
