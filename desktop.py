#!/usr/bin/env python
# -*- coding: utf-8 -*-
#  This file is part of Apocrypha, a fork of Calibre-Web.
#  Licensed under the GNU General Public License v3 or later.
"""Apocrypha as a desktop app.

The window process starts this same program again with --server, which runs
Calibre-Web on 127.0.0.1 only, then shows it in a native web view.
"""

import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
import traceback

APP_NAME = "Apocrypha"
BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def data_dir():
    override = os.environ.get("APOCRYPHA_HOME")
    if override:
        return override
    home = os.path.expanduser("~")
    if sys.platform == "darwin":
        return os.path.join(home, "Library", "Application Support", APP_NAME)
    if os.name == "nt":
        return os.path.join(os.environ.get("APPDATA", home), APP_NAME)
    return os.path.join(os.environ.get("XDG_DATA_HOME", os.path.join(home, ".local", "share")), APP_NAME)


def prepare_folders():
    root = data_dir()
    folders = {name: os.path.join(root, name) for name in ("config", "cache", "Library")}
    for folder in folders.values():
        os.makedirs(folder, exist_ok=True)
    database = os.path.join(folders["Library"], "metadata.db")
    if not os.path.exists(database):
        shutil.copyfile(os.path.join(BASE_DIR, "library", "metadata.db"), database)
    os.environ["CALIBRE_DBPATH"] = folders["config"]
    os.environ["CACHE_DIRECTORY"] = folders["cache"]
    os.environ["APOCRYPHA_DESKTOP"] = "1"
    return folders


def configure(settings_db, library, port):
    """Set what a single-user desktop install needs before Calibre-Web starts."""
    from werkzeug.security import generate_password_hash
    from cps import config_sql, ub

    first_run = not os.path.exists(settings_db)
    ub.init_db(settings_db)
    key, _ = config_sql.get_encryption_key(os.path.dirname(settings_db))
    config_sql.load_configuration(ub.session, key)
    settings = ub.session.query(config_sql._Settings).one()
    settings.config_port = port
    if not settings.config_calibre_dir:
        settings.config_calibre_dir = library
    if first_run:
        settings.config_uploading = 1
        settings.config_calibre_web_title = APP_NAME
        from cps.file_helper import error as no_libmagic
        if no_libmagic:
            # No libmagic (stock macOS): rely on the file extension check.
            settings.config_check_extensions = False
        # Nobody types this password: the window signs in with a launch token.
        admin = ub.session.query(ub.User).filter(ub.User.name == "admin").one()
        admin.password = generate_password_hash(secrets.token_urlsafe(24))
    ub.session.commit()


def quit_with_parent():
    """Stop the server if the window process dies without stopping it."""
    parent = os.getppid()

    def watch():
        if os.name == "nt":
            # Windows keeps reporting a dead parent's id, so wait on the process.
            import ctypes
            kernel32 = ctypes.windll.kernel32
            kernel32.OpenProcess.restype = ctypes.c_void_p
            kernel32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
            handle = kernel32.OpenProcess(0x00100000, False, parent)  # SYNCHRONIZE
            if not handle:
                return
            kernel32.WaitForSingleObject(handle, 0xFFFFFFFF)
        else:
            while os.getppid() == parent:
                time.sleep(1)
        os._exit(0)

    threading.Thread(target=watch, daemon=True).start()


def ensure_streams():
    """A windowed Windows build has no stdout or stderr; give libraries one."""
    for name in ("stdout", "stderr"):
        if getattr(sys, name) is None:
            setattr(sys, name, open(os.devnull, "w"))


def serve(port):
    quit_with_parent()
    folders = prepare_folders()
    settings_db = os.path.join(folders["config"], "app.db")
    sys.argv = [sys.argv[0], "-p", settings_db, "-i", "127.0.0.1",
                "-o", os.path.join(folders["config"], "apocrypha.log")]
    configure(settings_db, folders["Library"], port)
    from cps.main import main
    main()


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def wait_for_server(server, port, timeout=60):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if server.poll() is not None:
            return False
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=1):
                return True
        except OSError:
            time.sleep(0.2)
    return False


# The web view has no tabs or toolbar: keep local links in the window and give
# the reader pages a way back.
PAGE_FIXES = """
(function () {
  function fixLinks(root) {
    root.querySelectorAll('a[target=_blank]').forEach(function (a) {
      if (a.origin === location.origin) a.removeAttribute('target');
    });
  }
  fixLinks(document);
  new MutationObserver(function (mutations) {
    mutations.forEach(function (m) {
      m.addedNodes.forEach(function (n) {
        if (n.nodeType === 1) fixLinks(n);
      });
    });
  }).observe(document.body, { childList: true, subtree: true });
})();
if (location.pathname.indexOf('/read/') === 0 && !document.getElementById('apocrypha-back')) {
  var back = document.createElement('button');
  back.id = 'apocrypha-back';
  back.textContent = '\\u2190 Library';
  back.style.cssText = 'position:fixed;left:12px;bottom:12px;z-index:100000;padding:6px 12px;'
    + 'border-radius:6px;border:1px solid #888;background:#222;color:#fff;cursor:pointer';
  back.onclick = function () { location.href = '/'; };
  document.body.appendChild(back);
}
"""


# A full-window cover, so the app visibly works and can't be used mid-update.
PROGRESS_SCREEN = """
(function (message, percent) {
  var box = document.getElementById('apocrypha-update');
  if (message === null) { if (box) box.remove(); return; }
  if (!box) {
    box = document.createElement('div');
    box.id = 'apocrypha-update';
    box.setAttribute('role', 'status');
    box.style.cssText = 'position:fixed;inset:0;z-index:2147483647;display:flex;flex-direction:column;'
      + 'align-items:center;justify-content:center;gap:16px;background:#141019;color:#fff;font:16px sans-serif';
    box.innerHTML = '<div></div><progress max="100" style="width:320px;height:12px;accent-color:#8b5cf6"></progress>'
      + '<small style="opacity:.7">Apocrypha will close and reopen by itself.</small>';
    document.body.appendChild(box);
  }
  box.firstChild.textContent = message + ' update' + (percent === null ? '\u2026' : ' \u2013 ' + percent + '%');
  var bar = box.querySelector('progress');
  if (percent === null) bar.removeAttribute('value'); else bar.value = percent;
})(ARGUMENTS);
"""

update_lock = threading.Lock()


def show_progress(window, message, percent=None):
    arguments = "{}, {}".format(json.dumps(message), json.dumps(percent))
    window.evaluate_js(PROGRESS_SCREEN.replace("ARGUMENTS", arguments))


def check_for_updates(window, quiet):
    """Offer a newer release. With `quiet`, say nothing unless there is one."""
    import app_update

    update = None
    if not update_lock.acquire(blocking=False):
        return  # already checking or installing
    try:
        update = app_update.check()
        if not update:
            if not quiet:
                window.create_confirmation_dialog(APP_NAME, "You have the latest version.")
            return
        if app_update.installed_app() and window.create_confirmation_dialog(
                APP_NAME, "Version {} is available. Install it and restart?".format(update["version"])):
            app_update.install(update, lambda *step: show_progress(window, *step))
            window.destroy()
    except Exception as e:  # an updater problem must never take the app down
        show_progress(window, None)
        # A failed install was asked for, so report it even after a quiet check.
        if not quiet or update:
            window.create_confirmation_dialog(APP_NAME, "Could not update: {}".format(e))
    finally:
        update_lock.release()


def show_window():
    import webview
    from webview.menu import Menu, MenuAction
    from source_browser import SourceBrowser

    port = free_port()
    token = secrets.token_urlsafe(32)
    command = [sys.executable]
    if not getattr(sys, "frozen", False):
        command.append(os.path.abspath(__file__))
    server = subprocess.Popen(command + ["--server", str(port)],
                              env=dict(os.environ, APOCRYPHA_TOKEN=token))
    try:
        if not wait_for_server(server, port):
            sys.exit("Apocrypha's library server did not start; see {}".format(
                os.path.join(data_dir(), "config", "apocrypha.log")))
        webview.settings["ALLOW_DOWNLOADS"] = True
        source_browser = SourceBrowser(port, token)
        window = webview.create_window(
            APP_NAME, "http://127.0.0.1:{}/desktop-login?token={}".format(port, token),
            width=1200, height=800, min_size=(800, 600), text_select=True,
            js_api=source_browser)
        source_browser._window = window
        window.events.closed += source_browser._shutdown
        window.events.loaded += lambda: window.evaluate_js(PAGE_FIXES)
        menu = [Menu("Updates", [MenuAction("Check for Updates", lambda: check_for_updates(window, False))])]
        # Linux builds bundle Qt; macOS and Windows use the system web view.
        webview.start(check_for_updates, (window, True), menu=menu, private_mode=False,
                      gui="qt" if sys.platform.startswith("linux") else None,
                      # macOS and Windows take the icon from the app itself.
                      icon=os.path.join(BASE_DIR, "assets", "icon.png")
                      if sys.platform.startswith("linux") else None,
                      storage_path=os.path.join(data_dir(), "webview"))
    finally:
        server.terminate()
        try:
            server.wait(10)
        except subprocess.TimeoutExpired:
            server.kill()


if __name__ == "__main__":
    ensure_streams()
    if len(sys.argv) == 3 and sys.argv[1] == "--server":
        serve(int(sys.argv[2]))
    else:
        try:
            show_window()
        except BaseException:
            # A windowed build has nowhere to print, so keep the reason on disk.
            os.makedirs(data_dir(), exist_ok=True)
            with open(os.path.join(data_dir(), "window.log"), "a", encoding="utf-8") as report:
                traceback.print_exc(file=report)
            raise
