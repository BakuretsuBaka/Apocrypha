# -*- coding: utf-8 -*-
#  This file is part of Apocrypha, a fork of Calibre-Web.
#  Licensed under the GNU General Public License v3 or later.
"""Signs the desktop window in with a secret that changes on every launch."""

import hmac
import os

from flask import Blueprint, abort, redirect, request, url_for

from . import logger, ub
from .cw_login import login_user

desktop = Blueprint("desktop", __name__)
log = logger.create()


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
