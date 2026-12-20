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
from browser_transport import broker

desktop = Blueprint("desktop", __name__)
log = logger.create()


def _require_native():
    expected = os.environ.get("APOCRYPHA_TOKEN", "")
    given = request.headers.get("X-Apocrypha-Token", "")
    if (not os.environ.get("APOCRYPHA_DESKTOP") or not expected
            or not hmac.compare_digest(given.encode(), expected.encode())):
        abort(403)


@desktop.route("/desktop-source/jobs", methods=["GET", "POST"])
@csrf.exempt
def source_jobs():
    _require_native()
    if request.method == "GET":
        return jsonify(jobs=broker.take())
    if request.content_length is None or request.content_length > 20 * 1024 * 1024:
        abort(413)
    data = request.get_json()
    if not isinstance(data, dict) or not isinstance(data.get("result"), dict):
        abort(400)
    broker.complete(data.get("id"), data["result"])
    return jsonify(accepted=True)


@desktop.route("/desktop-source/<source_id>", methods=["GET", "POST"])
@csrf.exempt
def source_session(source_id):
    # This is IPC from the native process, not a browser-accessible cookie API.
    _require_native()
    source = discover_sources.SOURCES.get(source_id)
    if not isinstance(source, discover_sources.BrowserSource):
        abort(404)
    if request.method == "GET":
        raw_query = request.args.get("q", "")[:200]
        query = raw_query.strip() if source_id == "welib" else " ".join(re.findall(r"\w+", raw_query))
        base = source._connect_base
        if base in source._failed_mirrors:
            base = next((m for m in source._mirrors if m not in source._failed_mirrors), base)
        if not query:
            path = "/"
        elif source_id in ("annas", "welib"):
            path = "/search?" + urlencode({"q": query})
        elif source_id == "zlib":
            path = "/s/" + quote(query, safe="")
        else:
            candidates = source.connection_urls(query)
            if not candidates:
                return jsonify(error="No LibGen mirror returned a catalogue. Try again later."), 503
            return jsonify(url=candidates[0], candidates=candidates, query=query, mirrors=source._mirrors)
        candidates = [base] + [m for m in source._mirrors if m != base]
        return jsonify(url=base + path, mirrors=source._mirrors, query=query,
                       candidates=[m + path for m in candidates])
    if request.content_length is None or request.content_length > 20 * 1024 * 1024:
        abort(413)
    data = request.get_json()
    if not isinstance(data, dict):
        abort(400)
    try:
        transport = (lambda url, params=None: broker.request(source_id, url, params=params)
                     ) if data.get("browser_transport") else None
        source.connect_browser(data["base"], data.get("cookies", []),
                               data.get("user_agent", ""), data.get("query", ""),
                               data.get("document", ""), browser_request=transport)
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
