import sys

# -*- mode: python ; coding: utf-8 -*-
# Build the desktop app:  pyinstaller --noconfirm Apocrypha.spec
from PyInstaller.utils.hooks import collect_all, collect_submodules

datas = [("cps", "cps"), ("library", "library"), ("assets/icon.png", "assets")]
binaries = []
# The application code is imported by the --server process.
hiddenimports = collect_submodules("cps")

for package in ("flask_babel", "babel", "flask_themes2", "flask_limiter", "limits",
                "apscheduler", "pycountry", "webview"):
    found = collect_all(package)
    datas += found[0]
    binaries += found[1]
    hiddenimports += found[2]

a = Analysis(["desktop.py"], pathex=["."], datas=datas, binaries=binaries,
             hiddenimports=hiddenimports)
pyz = PYZ(a.pure)
mac = sys.platform == "darwin"
icon = "assets/Apocrypha.icns" if mac else "assets/Apocrypha.ico"
exe = EXE(pyz, a.scripts, exclude_binaries=True, name="Apocrypha", console=False, icon=icon)
coll = COLLECT(exe, a.binaries, a.datas, name="Apocrypha")
if mac:
    app = BUNDLE(coll, name="Apocrypha.app", icon=icon, bundle_identifier="io.github.bakuretsubaka.apocrypha",
                 info_plist={
                     "NSHighResolutionCapable": True,
                     # The window loads the app's own engine over http on 127.0.0.1.
                     "NSAppTransportSecurity": {"NSAllowsLocalNetworking": True},
                 })
