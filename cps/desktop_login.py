# -*- coding: utf-8 -*-
#  This file is part of Apocrypha, a fork of Calibre-Web.
#  Licensed under the GNU General Public License v3 or later.
"""Signs the desktop window in with a secret that changes on every launch."""

import hmac
import os
import re

from flask import Blueprint, abort, jsonify, redirect, request, url_for
from urllib.parse import quote, urlencode

from . import csrf, discover_sources, logger, ub
from .cw_login import login_user

desktop = Blueprint("desktop", __name__)
log = logger.create()


@desktop.route("/desktop-source/<source_id>", methods=["GET", "POST"])
@csrf.exempt
def source_session(source_id):
    # This is IPC from the native process, not a browser-accessible cookie API.
    expected = os.environ.get("APOCRYPHA_TOKEN", "")
    given = request.headers.get("X-Apocrypha-Token", "")
    if (not os.environ.get("APOCRYPHA_DESKTOP") or not expected
            or not hmac.compare_digest(given.encode(), expected.encode())):
        abort(403)
    source = discover_sources.SOURCES.get(source_id)
    if not isinstance(source, discover_sources.BrowserSource):
        abort(404)
    if request.method == "GET":
        query = " ".join(re.findall(r"\w+", request.args.get("q", "")[:200]))
        base = source._connect_base
        if source_id == "annas":
            path = "/search?" + urlencode({"q": query})
        elif source_id == "zlib":
            path = "/s/" + quote(query, safe="")
        else:
            path = "/index.php?" + urlencode({"req": query, "covers": "on", "gmode": "on", "res": 25})
        return jsonify(url=base + path, mirrors=source._mirrors, query=query)
    if request.content_length is None or request.content_length > 6 * 1024 * 1024:
        abort(413)
    data = request.get_json()
    if not isinstance(data, dict):
        abort(400)
    try:
        source.connect_browser(data["base"], data.get("cookies", []),
                               data.get("user_agent", ""), data.get("query", ""),
                               data.get("document", ""))
    except (ValueError, KeyError, TypeError) as exc:
        return jsonify(error=str(exc)), 400
    return jsonify(connected=True)


@desktop.route("/desktop-login")
def desktop_login():
    expected = os.environ.get("APOCRYPHA_TOKEN", "")
    given = request.args.get("token", "")
    if not expected or not hmac.compare_digest(given.encode(), expected.encode()):
        abort(403)
    user = ub.session.query(ub.User).filter(ub.User.name == "admin").first()
    if user is None:
        abort(403)
    login_user(user, remember=False)
    log.info("Desktop window signed in")
    return redirect(url_for("web.index"))
