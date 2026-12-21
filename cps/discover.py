# -*- coding: utf-8 -*-
#  This file is part of Apocrypha, a fork of Calibre-Web.
#  Licensed under the GNU General Public License v3 or later.
"""The "Find books" page: search the sources and add a book to the library."""

import tempfile
import os

import requests
from flask import Blueprint, abort, flash, make_response, jsonify, redirect, request, url_for
from flask_babel import gettext as _
from markupsafe import Markup
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm.exc import StaleDataError
from werkzeug.datastructures import FileStorage

from . import calibre_db, config, discover_sources, helper, logger, uploader
from .editbooks import create_book_on_upload, edit_book_comments, move_coverfile, upload_required
from .file_helper import get_temp_dir
from .render_template import render_title_template
from .usermanagement import login_required_if_no_ano

discover = Blueprint("discover", __name__)
log = logger.create()


@discover.route("/discover")
@login_required_if_no_ano
@upload_required
def index():
    query = request.args.get("q", "").strip()[:200]
    chosen = request.args.getlist("source") or list(discover_sources.SOURCES)
    errors = {}
    results, failed = discover_sources.search(query, chosen, errors=errors) if query else ([], [])
    return render_title_template("discover.html", title=_("Find books"), page="findbooks",
                                 query=query, chosen=chosen, results=results, failed=failed,
                                 errors=errors, sources=discover_sources.SOURCES)


@discover.route("/discover/more")
@login_required_if_no_ano
@upload_required
def more():
    """The next page of results as card markup, for endless scrolling."""
    query = request.args.get("q", "").strip()[:200]
    try:
        page = min(max(int(request.args.get("page", "2")), 1), 100)
    except ValueError:
        abort(400)
    chosen = request.args.getlist("source") or list(discover_sources.SOURCES)
    errors = {}
    results, failed = discover_sources.search(query, chosen, errors=errors, page=page) if query else ([], [])
    response = make_response(render_title_template("discover_cards.html", results=results, query=query))
    # Stop as soon as every source that answered has run dry.
    response.headers["X-Has-More"] = "1" if results else "0"
    return response


def _add_to_library(path, extension, title, author, source=None, source_id=None):
    """Run a downloaded file through Calibre-Web's normal upload pipeline."""
    calibre_db.create_functions(config)
    with open(path, "rb") as stream:
        storage = FileStorage(stream=stream, filename="{}.{}".format(
            helper.get_valid_filename(title, chars=96), extension))
        meta = uploader.upload(storage, "")
    # PDF scans rarely carry usable metadata, so prefer what the source said.
    if extension == "pdf":
        meta = meta._replace(title=title, author=author or meta.author)

    # Files with no picture of their own (most PDFs) get the source's cover.
    if source and (extension == "pdf" or not meta.cover):
        cover_path = path + ".cover.jpg"
        if discover_sources.download_cover(source, source_id, cover_path):
            meta = meta._replace(cover=cover_path)

    book, authors, title_dir = create_book_on_upload(False, meta)
    changed = edit_book_comments(Markup(meta.description).unescape(), book)
    book_id = book.id
    error = helper.update_dir_structure(book_id, config.get_book_path(), authors[0],
                                        meta.file_path, title_dir + meta.extension.lower())
    if error:
        raise OSError(error)
    move_coverfile(meta, book)
    if changed:
        calibre_db.set_metadata_dirty(book_id)
    calibre_db.session.commit()
    helper.add_book_to_thumbnail_cache(book_id)
    return book_id


@discover.route("/discover/cover")
@login_required_if_no_ano
@upload_required
def cover():
    try:
        data, mime_type = discover_sources.fetch_cover(request.args.get("path"))
    except (ValueError, requests.RequestException):
        abort(404)
    response = make_response(data)
    response.headers["Content-Type"] = mime_type
    response.headers["Cache-Control"] = "private, max-age=86400"
    return response


@discover.route("/discover/add", methods=["POST"])
@login_required_if_no_ano
@upload_required
def add():
    title = request.form.get("title", "").strip()[:300] or "Untitled"
    author = request.form.get("author", "").strip()[:300]
    back = url_for("discover.index", q=request.form.get("q", ""))
    wants_json = request.accept_mimetypes.best == "application/json"

    def failure(message):
        calibre_db.session.rollback()
        if wants_json:
            return jsonify(error=message), 422
        flash(message, category="error")
        return redirect(back)

    try:
        with tempfile.TemporaryDirectory(dir=get_temp_dir()) as directory:
            path = os.path.join(directory, "book")
            with open(path, "w+b") as target:
                extension = discover_sources.download(request.form.get("source"),
                                                      request.form.get("id"), target)
            book_id = _add_to_library(path, extension, title, author,
                                      request.form.get("source"), request.form.get("id"))
    except requests.RequestException as exc:
        return failure(discover_sources.failure_reason(exc))
    except ValueError as exc:
        return failure(str(exc))
    except (OSError, OperationalError, IntegrityError, StaleDataError) as exc:
        log.error_or_exception("Import failed ({})".format(type(exc).__name__))
        return failure(_("Could not save this book in the library."))
    location = url_for("web.show_book", book_id=book_id)
    if wants_json:
        return jsonify(book_id=book_id, location=location), 201
    flash(_("Added to your library: %(title)s", title=title), category="success")
    return redirect(location)
