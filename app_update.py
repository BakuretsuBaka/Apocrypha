# -*- coding: utf-8 -*-
#  This file is part of Apocrypha, a fork of Calibre-Web.
#  Licensed under the GNU General Public License v3 or later.
"""Self-update from the project's GitHub releases (macOS, Windows and Linux)."""

import hashlib
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zipfile

import requests

from version import VERSION

REPOSITORY = "BakuretsuBaka/Apocrypha"
LATEST_URL = "https://api.github.com/repos/{}/releases/latest".format(REPOSITORY)
DOWNLOAD_PREFIX = "https://github.com/{}/releases/download/".format(REPOSITORY)
HEADERS = {"User-Agent": "Apocrypha-updater"}


def parse_version(text):
    match = re.match(r"^v?(\d+)\.(\d+)\.(\d+)$", (text or "").strip())
    return tuple(int(part) for part in match.groups()) if match else None


def asset_name():
    arm = platform.machine().lower() in ("arm64", "aarch64")
    arch = "arm64" if arm else "x86_64"
    if sys.platform == "darwin":
        return "Apocrypha-macos-{}.zip".format(arch)
    if os.name == "nt":
        return "Apocrypha-windows-{}.zip".format(arch)
    return "Apocrypha-linux-{}.tar.gz".format(arch)


def find_update(release, current=VERSION):
    """Return the download for a release newer than `current`, else None."""
    latest = parse_version(release.get("tag_name"))
    if latest is None or latest <= parse_version(current):
        return None
    for asset in release.get("assets", []):
        url = asset.get("browser_download_url", "")
        digest = asset.get("digest") or ""
        # Without a published checksum there is nothing to verify against.
        if (asset.get("name") == asset_name() and url.startswith(DOWNLOAD_PREFIX)
                and digest.startswith("sha256:")):
            return {"version": "{}.{}.{}".format(*latest), "url": url, "sha256": digest[7:]}
    return None


def check():
    """Ask GitHub for a newer version. Raises requests.RequestException if unreachable."""
    response = requests.get(LATEST_URL, headers=HEADERS, timeout=15)
    if response.status_code == 404:
        return None  # no release published yet
    response.raise_for_status()
    return find_update(response.json())


def executable_name():
    return "Apocrypha.exe" if os.name == "nt" else "Apocrypha"


def installed_app():
    """The folder an update replaces, or None if it isn't safe to replace one."""
    if not getattr(sys, "frozen", False):
        return None
    path = os.path.abspath(sys.executable)
    if sys.platform == "darwin":
        while path != os.path.dirname(path):
            if path.endswith(".app"):
                return path
            path = os.path.dirname(path)
        return None
    folder = os.path.dirname(path)
    # Only swap a folder holding nothing but the app: if it was unpacked
    # straight into Downloads, replacing "its folder" would take other files.
    if set(os.listdir(folder)) <= {executable_name(), "_internal"}:
        return folder
    return None


# Each waits for the app to quit, swaps the new copy in (restoring the old one
# if that fails), then reopens it.
UNIX_SWAP = """
while kill -0 "$1" 2>/dev/null; do sleep 0.5; done
rm -rf "$3.old"
mv "$3" "$3.old" || exit 1
if mv "$2" "$3"; then rm -rf "$3.old"; else mv "$3.old" "$3"; fi
if [ -d "$3/Contents" ]; then open "$3"; else "$3/Apocrypha" >/dev/null 2>&1 & fi
"""

WINDOWS_SWAP = """
Wait-Process -Id $env:APOCRYPHA_PID -ErrorAction SilentlyContinue
$old = "$env:APOCRYPHA_APP.old"
Remove-Item -Recurse -Force $old -ErrorAction SilentlyContinue
try { Move-Item $env:APOCRYPHA_APP $old -ErrorAction Stop } catch { exit 1 }
try { Move-Item $env:APOCRYPHA_NEW $env:APOCRYPHA_APP -ErrorAction Stop
      Remove-Item -Recurse -Force $old -ErrorAction SilentlyContinue }
catch { Move-Item $old $env:APOCRYPHA_APP }
Start-Process (Join-Path $env:APOCRYPHA_APP "Apocrypha.exe")
"""


def unpack(archive, work):
    """Extract a release archive and return the new app inside it."""
    if sys.platform == "darwin":
        subprocess.run(["ditto", "-x", "-k", archive, work], check=True)
        return os.path.join(work, "Apocrypha.app")
    if os.name == "nt":
        with zipfile.ZipFile(archive) as bundle:
            bundle.extractall(work)
    else:
        with tarfile.open(archive) as bundle:
            bundle.extractall(work, filter="data")
    return os.path.join(work, "Apocrypha")


def swap(new_app, app):
    """Start the helper that replaces the app once this process exits."""
    if os.name == "nt":
        env = dict(os.environ, APOCRYPHA_PID=str(os.getpid()), APOCRYPHA_APP=app, APOCRYPHA_NEW=new_app)
        subprocess.Popen(["powershell", "-NoProfile", "-NonInteractive", "-Command", WINDOWS_SWAP],
                         env=env, cwd=tempfile.gettempdir(),
                         creationflags=subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP)
    else:
        subprocess.Popen(["/bin/sh", "-c", UNIX_SWAP, "swap", str(os.getpid()), new_app, app],
                         cwd=tempfile.gettempdir(), start_new_session=True)


def install(update, progress=lambda message, percent=None: None):
    """Download and verify the update. It is applied once this process exits.

    `progress(message, percent)` is told what is happening; percent is None
    when there's no telling how long a step takes.
    """
    app = installed_app()
    if app is None:
        raise RuntimeError("Updates need the packaged app in a folder of its own.")
    parent = os.path.dirname(app)
    if not os.access(parent, os.W_OK):
        raise RuntimeError("Move Apocrypha to a folder you can write to, then try again.")
    # Next to the app, so the final move never crosses drives.
    work = tempfile.mkdtemp(prefix=".apocrypha-update-", dir=parent)
    try:
        archive = os.path.join(work, "update")
        checksum = hashlib.sha256()
        with requests.get(update["url"], headers=HEADERS, stream=True, timeout=60) as response:
            response.raise_for_status()
            total = int(response.headers.get("Content-Length") or 0)
            done, shown = 0, -1
            progress("Downloading", 0 if total else None)
            with open(archive, "wb") as target:
                for chunk in response.iter_content(256 * 1024):
                    checksum.update(chunk)
                    target.write(chunk)
                    done += len(chunk)
                    percent = min(100, done * 100 // total) if total else None
                    if percent is not None and percent != shown:
                        progress("Downloading", percent)
                        shown = percent
        progress("Installing")
        if checksum.hexdigest() != update["sha256"]:
            raise RuntimeError("The download was damaged. Nothing was changed.")
        new_app = unpack(archive, work)
        if not os.path.isdir(new_app):
            raise RuntimeError("The update did not contain the app.")
    except Exception:
        shutil.rmtree(work, ignore_errors=True)
        raise
    progress("Restarting")
    swap(new_app, app)
