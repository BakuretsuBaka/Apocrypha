# -*- coding: utf-8 -*-
#  This file is part of Apocrypha, a fork of Calibre-Web.
#  Licensed under the GNU General Public License v3 or later.
"""Self-update from the project's GitHub releases (macOS app bundle)."""

import hashlib
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile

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
    arch = "arm64" if platform.machine() == "arm64" else "x86_64"
    return "Apocrypha-macos-{}.zip".format(arch)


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


def app_bundle():
    """Path of the running .app, or None when run from source."""
    if sys.platform != "darwin" or not getattr(sys, "frozen", False):
        return None
    path = os.path.abspath(sys.executable)
    while path != os.path.dirname(path):
        if path.endswith(".app"):
            return path
        path = os.path.dirname(path)
    return None


# Waits for the app to quit, swaps the bundle (restoring the old one if the
# move fails), then reopens it. Arguments: pid, new bundle, installed bundle.
SWAP_SCRIPT = """
while kill -0 "$1" 2>/dev/null; do sleep 0.5; done
rm -rf "$3.old"
mv "$3" "$3.old" || exit 1
if mv "$2" "$3"; then rm -rf "$3.old"; else mv "$3.old" "$3"; fi
open "$3"
"""


def install(update):
    """Download and verify the update. It is applied once this process exits."""
    bundle = app_bundle()
    if bundle is None:
        raise RuntimeError("Updates can only be installed into the packaged app.")
    if not os.access(os.path.dirname(bundle), os.W_OK):
        raise RuntimeError("Move Apocrypha to a folder you can write to, then try again.")
    work = tempfile.mkdtemp(prefix="apocrypha-update-")
    archive = os.path.join(work, "update.zip")
    checksum = hashlib.sha256()
    with requests.get(update["url"], headers=HEADERS, stream=True, timeout=60) as response:
        response.raise_for_status()
        with open(archive, "wb") as target:
            for chunk in response.iter_content(256 * 1024):
                checksum.update(chunk)
                target.write(chunk)
    if checksum.hexdigest() != update["sha256"]:
        shutil.rmtree(work, ignore_errors=True)
        raise RuntimeError("The download was damaged. Nothing was changed.")
    subprocess.run(["ditto", "-x", "-k", archive, work], check=True)
    new_bundle = os.path.join(work, "Apocrypha.app")
    if not os.path.isdir(new_bundle):
        raise RuntimeError("The update did not contain the app.")
    subprocess.Popen(["/bin/sh", "-c", SWAP_SCRIPT, "swap", str(os.getpid()), new_bundle, bundle],
                     start_new_session=True)
