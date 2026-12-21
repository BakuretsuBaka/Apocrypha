# -*- coding: utf-8 -*-
#  This file is part of Apocrypha, a fork of Calibre-Web.
#  Licensed under the GNU General Public License v3 or later.
"""Book sources for the "Find books" page.

The client names a source and a book id; download URLs are always built here,
never taken from the request.
"""

import re
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from urllib.parse import quote
from xml.etree import ElementTree

import logging

import requests
from lxml import etree, html

log = logging.getLogger("cps.discover_sources")

HEADERS = {"User-Agent": "Apocrypha/0.2 (desktop book library)"}
TIMEOUT = (10, 30)
MAX_BYTES = 300 * 1024 * 1024
ATOM = "{http://www.w3.org/2005/Atom}"


def failure_reason(exc):
    """Keep credentials and signed download URLs out of the UI and logs."""
    if isinstance(exc, requests.Timeout):
        return "The source timed out."
    if isinstance(exc, requests.HTTPError) and exc.response is not None:
        return "The source returned HTTP {}.".format(exc.response.status_code)
    if isinstance(exc, requests.RequestException):
        return "Could not connect to the source."
    if isinstance(exc, etree.ParserError):
        return "The source returned an empty or invalid page."
    return str(exc)


def _get(url, timeout=TIMEOUT, **kwargs):
    response = requests.get(url, headers=HEADERS, timeout=timeout, **kwargs)
    response.raise_for_status()
    return response


def public_domain_year():
    """Works published before this year are in the US public domain."""
    return date.today().year - 95


def clean_author(name):
    """'Shelley, Mary, 1797-1851' -> 'Mary Shelley'."""
    name = re.sub(r",?\s*\(?\b\d{3,4}\??\s*-\s*(\d{3,4}\??)?\)?", "", name or "")
    name = name.strip(" ,.;")
    parts = [p.strip() for p in name.split(",")]
    if len(parts) == 2 and all(parts):
        name = "{} {}".format(parts[1], parts[0])
    return name


class Gutenberg:
    name = "Project Gutenberg"
    id_pattern = re.compile(r"^\d{1,7}$")

    PAGE_SIZE = 25

    def search(self, query, page=1):
        feed = ElementTree.fromstring(
            _get("https://www.gutenberg.org/ebooks/search.opds/",
                 params={"query": query, "start_index": (page - 1) * self.PAGE_SIZE + 1}).content)
        results = []
        for entry in feed.findall(ATOM + "entry"):
            match = re.search(r"/ebooks/(\d+)\.opds", entry.findtext(ATOM + "id", ""))
            if not match:
                continue  # navigation entries such as "Authors"
            book_id = match.group(1)
            results.append({
                "id": book_id,
                "title": entry.findtext(ATOM + "title", "").strip(),
                "author": entry.findtext(ATOM + "content", "").strip(),
                "year": "",
                "cover": "https://www.gutenberg.org/cache/epub/{0}/pg{0}.cover.medium.jpg".format(book_id),
                "page": "https://www.gutenberg.org/ebooks/" + book_id,
            })
        return results

    def cover_url(self, book_id):
        return "https://www.gutenberg.org/cache/epub/{0}/pg{0}.cover.medium.jpg".format(book_id)

    def resolve(self, book_id):
        return "https://www.gutenberg.org/ebooks/{}.epub3.images".format(book_id), "epub"


class StandardEbooks:
    name = "Standard Ebooks"
    id_pattern = re.compile(r"^[a-z0-9-]+(/[a-z0-9-]+){1,3}$")

    def search(self, query, page=1):
        try:
            response = _get("https://standardebooks.org/ebooks", params={"query": query, "page": page})
        except requests.HTTPError as exc:
            if page > 1 and exc.response is not None and exc.response.status_code == 404:
                return []  # past the last page
            raise
        document = html.fromstring(response.content)
        results = []
        for item in document.xpath('//li[@typeof="schema:Book"]'):
            path = item.get("about", "")
            if not path.startswith("/ebooks/"):
                continue
            names = [n.text_content().strip() for n in item.xpath('.//*[@property="schema:name"]')]
            if not names:
                continue
            images = item.xpath('.//img/@src')
            results.append({
                "id": path[len("/ebooks/"):],
                "title": names[0],
                "author": ", ".join(names[1:]),
                "year": "",
                "cover": "",
                # Standard Ebooks refuses hotlinked images, so the app fetches them itself.
                "cover_path": images[0] if images else "",
                "page": "https://standardebooks.org" + path,
            })
        return results

    def resolve(self, book_id):
        url = "https://standardebooks.org/ebooks/{}/downloads/{}.epub".format(
            book_id, book_id.replace("/", "_"))
        # The site answers with a "your download has started" page that
        # forwards to the file; follow it the way a browser would.
        page = _get(url).content
        forward = re.search(rb'http-equiv="refresh" content="0; url=(/ebooks/[^"]+)"', page)
        if forward:
            url = "https://standardebooks.org" + forward.group(1).decode("ascii")
        return url, "epub"


class InternetArchive:
    name = "Internet Archive"
    id_pattern = re.compile(r"^[A-Za-z0-9._-]{1,120}$")

    @staticmethod
    def _open_filter():
        return ("mediatype:texts AND -access-restricted-item:true AND "
                "(format:EPUB OR format:\"Text PDF\") AND "
                "(date:[1000-01-01 TO {}-12-31] OR licenseurl:(*creativecommons* OR *publicdomain*))"
                .format(public_domain_year() - 1))

    def search(self, query, page=1):
        words = " ".join(re.findall(r"\w+", query))
        if not words:
            return []
        data = _get("https://archive.org/advancedsearch.php", params={
            "q": "({}) AND {}".format(words.lower(), self._open_filter()),
            "fl[]": ["identifier", "title", "creator", "year"],
            "sort[]": "downloads desc",
            "rows": 25,
            "page": page,
            "output": "json",
        }).json()
        results = []
        for doc in data.get("response", {}).get("docs", []):
            creator = doc.get("creator", "")
            if isinstance(creator, list):
                creator = creator[0] if creator else ""
            title = doc.get("title", "")
            if isinstance(title, list):
                title = title[0] if title else ""
            book_id = doc["identifier"]
            results.append({
                "id": book_id,
                "title": title or book_id,
                "author": clean_author(creator),
                "year": str(doc.get("year", "")),
                "cover": "https://archive.org/services/img/" + quote(book_id),
                "page": "https://archive.org/details/" + quote(book_id),
            })
        return results

    def cover_url(self, book_id):
        return "https://archive.org/services/img/" + quote(book_id)

    def resolve(self, book_id):
        item = _get("https://archive.org/metadata/" + quote(book_id)).json()
        metadata = item.get("metadata", {})
        if str(metadata.get("access-restricted-item", "")).lower() == "true":
            raise ValueError("This item is lending-only and can't be downloaded.")
        licence = str(metadata.get("licenseurl", ""))
        year = re.match(r"\d{4}", str(metadata.get("date", "") or metadata.get("year", "")))
        is_old = year is not None and int(year.group()) < public_domain_year()
        if not (is_old or "creativecommons" in licence or "publicdomain" in licence):
            raise ValueError("This item isn't marked as public domain or openly licensed.")
        files = [f for f in item.get("files", []) if str(f.get("private", "")).lower() != "true"]
        for suffix, extension in ((".epub", "epub"), (".pdf", "pdf")):
            matches = sorted((f["name"] for f in files if f["name"].lower().endswith(suffix)),
                             key=lambda n: (n.lower().endswith("_text.pdf"), len(n)))
            if matches:
                return ("https://archive.org/download/{}/{}".format(quote(book_id), quote(matches[0])),
                        extension)
        raise ValueError("No downloadable EPUB or PDF in this item.")


SOURCES = {
    "standardebooks": StandardEbooks(),
    "gutenberg": Gutenberg(),
    "archive": InternetArchive(),
}


def download_cover(source_id, book_id, target):
    """Save the source's own cover thumbnail (a JPEG) to `target`; return True if it did.

    Never raises: a missing or broken cover must not stop a book from being added.
    """
    source = SOURCES.get(source_id)
    url = source.cover_url(book_id) if source is not None and hasattr(source, "cover_url") else None
    if not url:
        return False
    try:
        response = _get(url, timeout=(5, 15))
        data = response.content
    except (requests.RequestException, ValueError):
        return False
    if not data.startswith(b"\xff\xd8") or not 2048 < len(data) < 10 * 1024 * 1024:
        return False
    with open(target, "wb") as handle:
        handle.write(data)
    return True


def standard_ebooks_cover(path):
    """Fetch one Standard Ebooks cover; return (bytes, mime type)."""
    if not re.match(r"^/images/covers/[A-Za-z0-9_@/-]+\.jpg$", path or ""):
        raise ValueError("Unknown cover.")
    response = _get("https://standardebooks.org" + path)
    return response.content, "image/jpeg"


def fetch_cover(path):
    """Fetch a cover image by its cover_path; return (bytes, mime type)."""
    if not path:
        raise ValueError("No cover path.")
    return standard_ebooks_cover(path)


def search(query, source_ids=None, errors=None, page=1):
    """Return ([result, ...], [name of each source that failed]) for one page of results."""
    chosen = [(k, v) for k, v in SOURCES.items() if not source_ids or k in source_ids]

    def run(entry):
        key, source = entry
        try:
            found = source.search(query, page)
        except (requests.RequestException, ElementTree.ParseError, etree.ParserError, ValueError) as exc:
            reason = failure_reason(exc)
            log.warning("Search failed for %s: %s", source.name, reason)
            if errors is not None:
                errors[key] = reason
            return [], source.name
        except Exception:
            # A parser bug in one source must not 500 the page and hide the others' results.
            log.exception("Search crashed for %s", source.name)
            if errors is not None:
                errors[key] = "This source returned something unexpected."
            return [], source.name
        for book in found:
            book.update(source=key, source_name=source.name)
        return found, None

    if not chosen:
        return [], []
    with ThreadPoolExecutor(max_workers=len(chosen)) as pool:
        outcomes = list(pool.map(run, chosen))
    return ([book for found, _ in outcomes for book in found],
            [failed for _, failed in outcomes if failed])


MAGIC_BYTES = {
    "epub": b"PK",
    "pdf": b"%PDF",
    "djvu": b"AT&T",
    "mobi": b"BOOK",
}


def download(source_id, book_id, target):
    """Download a book into the open binary file `target`; return its extension."""
    source = SOURCES.get(source_id)
    if source is None or not source.id_pattern.fullmatch(book_id or "") or ".." in book_id:
        raise ValueError("Unknown book.")
    log.info("Downloading %s/%s", source_id, book_id)
    url, extension = source.resolve(book_id)
    target.seek(0)
    target.truncate()
    return _receive_book(source, url, extension, target)


def _receive_book(source, url, extension, target):
    stream_fn = getattr(source, "stream", None)
    ctx = stream_fn(url) if stream_fn else _get(url, stream=True)
    with ctx as response:
        content_type = response.headers.get("Content-Type", "").lower()
        if "text/html" in content_type or "application/xhtml" in content_type:
            raise ValueError("The source returned a web page. Open the book listing to check download availability.")
        for chunk in response.iter_content(64 * 1024):
            if target.tell() + len(chunk) > MAX_BYTES:
                raise ValueError("The file is too large.")
            target.write(chunk)
    if not target.tell():
        raise ValueError("The source returned an empty file.")
    target.flush()
    target.seek(0)
    prefix = target.read(1024)
    if prefix.lstrip(b"\xef\xbb\xbf \t\r\n").lower().startswith((b"<!doctype html", b"<html", b"<head", b"<body")):
        raise ValueError("The source returned a web page. Open the book listing to check download availability.")
    # Signed links can omit the real suffix or end in a script name.
    if b"%PDF-" in prefix[:1024]:
        return "pdf"
    if prefix.startswith(b"AT&TFORM"):
        return "djvu"
    if prefix[60:68] in (b"BOOKMOBI", b"TEXtREAd"):
        return "azw3" if extension == "azw3" else "mobi"
    if prefix.startswith(b"PK"):
        try:
            with zipfile.ZipFile(target) as archive:
                if "META-INF/container.xml" in archive.namelist():
                    return "epub"
        except zipfile.BadZipFile:
            raise ValueError("The source returned an incomplete archive.")
    if extension in MAGIC_BYTES:
        raise ValueError("{} did not return a valid {} file.".format(source.name, extension.upper()))
    return extension
