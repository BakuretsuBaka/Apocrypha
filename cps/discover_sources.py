# -*- coding: utf-8 -*-
#  This file is part of Apocrypha, a fork of Calibre-Web.
#  Licensed under the GNU General Public License v3 or later.
"""Book sources for the "Find books" page.

Only public-domain and openly licensed books are offered. The client names a
source and a book id; download URLs are always built here, never taken from
the request.
"""

import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from urllib.parse import quote
from xml.etree import ElementTree

import requests
from lxml import html

HEADERS = {"User-Agent": "Apocrypha/0.1 (desktop book library)"}
TIMEOUT = (10, 30)
MAX_BYTES = 300 * 1024 * 1024
ATOM = "{http://www.w3.org/2005/Atom}"


def _get(url, **kwargs):
    response = requests.get(url, headers=HEADERS, timeout=TIMEOUT, **kwargs)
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

    def search(self, query):
        feed = ElementTree.fromstring(
            _get("https://www.gutenberg.org/ebooks/search.opds/", params={"query": query}).content)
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

    def resolve(self, book_id):
        return "https://www.gutenberg.org/ebooks/{}.epub3.images".format(book_id), "epub"


class StandardEbooks:
    name = "Standard Ebooks"
    id_pattern = re.compile(r"^[a-z0-9-]+(/[a-z0-9-]+){1,3}$")

    def search(self, query):
        page = html.fromstring(_get("https://standardebooks.org/ebooks", params={"query": query}).content)
        results = []
        for item in page.xpath('//li[@typeof="schema:Book"]'):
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

    def search(self, query):
        words = " ".join(re.findall(r"\w+", query))
        if not words:
            return []
        data = _get("https://archive.org/advancedsearch.php", params={
            "q": "({}) AND {}".format(words.lower(), self._open_filter()),
            "fl[]": ["identifier", "title", "creator", "year"],
            "sort[]": "downloads desc",
            "rows": 25,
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


def standard_ebooks_cover(path):
    """Fetch one Standard Ebooks cover; return (bytes, mime type)."""
    if not re.match(r"^/images/covers/[A-Za-z0-9_@/-]+\.jpg$", path or ""):
        raise ValueError("Unknown cover.")
    response = _get("https://standardebooks.org" + path)
    return response.content, "image/jpeg"


def search(query, source_ids=None):
    """Return ([result, ...], [name of each source that failed])."""
    chosen = [(k, v) for k, v in SOURCES.items() if not source_ids or k in source_ids]

    def run(entry):
        key, source = entry
        try:
            found = source.search(query)
        except (requests.RequestException, ElementTree.ParseError, ValueError):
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


def download(source_id, book_id, target):
    """Download a book into the open binary file `target`; return its extension."""
    source = SOURCES.get(source_id)
    if source is None or not source.id_pattern.match(book_id or "") or ".." in book_id:
        raise ValueError("Unknown book.")
    url, extension = source.resolve(book_id)
    size = 0
    first = b""
    with _get(url, stream=True) as response:
        for chunk in response.iter_content(64 * 1024):
            first = first or chunk[:4]
            size += len(chunk)
            if size > MAX_BYTES:
                raise ValueError("The file is too large.")
            target.write(chunk)
    if not first.startswith(b"PK" if extension == "epub" else b"%PDF"):
        raise ValueError("{} did not return a book file.".format(source.name))
    target.flush()
    return extension
