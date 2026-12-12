"""Tests for the Library Genesis provider in discover_sources.

These tests import discover_sources directly to avoid pulling in the full
application through cps/__init__.py.  The existing test_apocrypha.py uses
``from cps import discover_sources``, which works in the CI image that has
all runtime dependencies installed.
"""

import importlib.util
import io
import os
import re

import pytest

FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures")

# Load the module directly so the tests run without tornado / gevent.
_spec = importlib.util.spec_from_file_location(
    "discover_sources",
    os.path.join(os.path.dirname(__file__), os.pardir, "cps", "discover_sources.py"),
)
ds = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ds)

LibraryGenesis = ds.LibraryGenesis
clean_author = ds.clean_author
MAGIC_BYTES = ds.MAGIC_BYTES


def _fixture(name):
    with open(os.path.join(FIXTURES, name), "rb") as f:
        return f.read()


# ---------------------------------------------------------------------------
# Search parsing
# ---------------------------------------------------------------------------

def _parse_fixture(filename="libgen_search.html"):
    from lxml import html

    page = html.fromstring(_fixture(filename))
    lg = LibraryGenesis(mirrors=["https://libgen.test"])
    table = page.xpath('//table[@id="tablelibgen"]')[0]
    results = []
    seen = set()
    for row in table.xpath('.//tbody/tr'):
        cells = row.xpath('td')
        if len(cells) < 10:
            continue
        md5 = lg._extract_md5(cells[9])
        if not md5 or md5 in seen:
            continue
        seen.add(md5)
        cover_src = (cells[0].xpath('.//img/@src') or [""])[0]
        title = lg._extract_title(cells[1])
        author = lg._clean_authors(cells[2].text_content().strip())
        year_text = cells[4].text_content().strip()
        year_match = re.match(r"\d{4}", year_text)
        from urllib.parse import urljoin, urlparse
        cover_path = ""
        if cover_src:
            full = urljoin("https://libgen.test/", cover_src)
            cover_path = "libgen:" + urlparse(full).path.lstrip("/")
        results.append({
            "id": md5,
            "title": title or "Untitled",
            "author": author,
            "year": year_match.group() if year_match else "",
            "cover_path": cover_path,
            "extension": cells[8].text_content().strip().lower(),
            "size": cells[7].text_content().strip(),
            "publisher": cells[3].text_content().strip(),
            "language": cells[5].text_content().strip(),
            "isbn": lg._extract_isbn(cells[1]),
        })
    return results


def test_parse_search_results_count():
    results = _parse_fixture()
    assert len(results) == 3


def test_parse_first_result_metadata():
    results = _parse_fixture()
    book = results[0]
    assert book["id"] == "aa11bb22cc33dd44ee55ff6677889900"
    assert book["title"] == "Sample Book Title"
    assert book["author"] == "John Doe; Jane Smith"
    assert book["year"] == "2020"
    assert book["extension"] == "epub"
    assert book["size"] == "5 MB"
    assert book["publisher"] == "Test Publisher"
    assert book["language"] == "English"
    assert "9781234567890" in book["isbn"]
    assert "1234567890" in book["isbn"]


def test_parse_html_entities_in_title():
    results = _parse_fixture()
    assert results[1]["title"] == "Another Book & More"


def test_parse_single_author():
    results = _parse_fixture()
    assert results[1]["author"] == "Single Author"


def test_parse_missing_metadata():
    results = _parse_fixture()
    book = results[2]
    assert book["id"] == "cc33dd44ee55ff66778899001122aabb"
    assert book["title"] == "No Cover Book"
    assert book["author"] == ""
    assert book["year"] == ""
    assert book["cover_path"] == ""
    assert book["isbn"] == ""
    assert book["extension"] == "djvu"


def test_parse_cover_path():
    results = _parse_fixture()
    assert "aa11bb22cc33dd44ee55ff6677889900_small.jpg" in results[0]["cover_path"]
    assert results[0]["cover_path"].startswith("libgen:")


def test_deduplication():
    results = _parse_fixture()
    md5s = [r["id"] for r in results]
    assert len(md5s) == len(set(md5s))


# ---------------------------------------------------------------------------
# MD5 extraction
# ---------------------------------------------------------------------------

def test_extract_md5_from_ads_link():
    from lxml import html
    cell = html.fromstring('<td><a href="/ads.php?md5=aa11bb22cc33dd44ee55ff6677889900">1</a></td>')
    assert LibraryGenesis._extract_md5(cell) == "aa11bb22cc33dd44ee55ff6677889900"


def test_extract_md5_missing():
    from lxml import html
    cell = html.fromstring('<td><a href="/other.php">1</a></td>')
    assert LibraryGenesis._extract_md5(cell) is None


def test_extract_md5_ignores_external_mirror():
    from lxml import html
    cell = html.fromstring(
        '<td><a href="https://example.com/book/aa11bb22cc33dd44ee55ff6677889900">1</a></td>')
    assert LibraryGenesis._extract_md5(cell) is None


# ---------------------------------------------------------------------------
# Title extraction
# ---------------------------------------------------------------------------

def test_extract_title_strips_isbn():
    from lxml import html
    cell = html.fromstring(
        '<td><a href="edition.php?id=1">Great Book <i></i></a>'
        '<a href="edition.php?id=1"><i><font color="green"> 9781234567890</font></a></i></td>')
    assert LibraryGenesis._extract_title(cell) == "Great Book"


def test_extract_title_no_isbn():
    from lxml import html
    cell = html.fromstring('<td><a href="edition.php?id=1">Just A Title <i></i></a></td>')
    assert LibraryGenesis._extract_title(cell) == "Just A Title"


def test_extract_title_collapses_whitespace():
    from lxml import html
    cell = html.fromstring('<td><a href="edition.php?id=1">Title   With\n  Spaces <i></i></a></td>')
    assert LibraryGenesis._extract_title(cell) == "Title With Spaces"


# ---------------------------------------------------------------------------
# ISBN extraction
# ---------------------------------------------------------------------------

def test_extract_isbn_multiple():
    from lxml import html
    cell = html.fromstring(
        '<td><a href="edition.php?id=1">Title</a>'
        '<font color="green"> 9781234567890; 1234567890; 978-0-123-45678-9</font></td>')
    isbn = LibraryGenesis._extract_isbn(cell)
    assert "9781234567890" in isbn
    assert "1234567890" in isbn
    assert "978-0-123-45678-9" in isbn


def test_extract_isbn_empty():
    from lxml import html
    cell = html.fromstring('<td><a href="edition.php?id=1">Title</a></td>')
    assert LibraryGenesis._extract_isbn(cell) == ""


# ---------------------------------------------------------------------------
# Author cleaning
# ---------------------------------------------------------------------------

def test_clean_authors_semicolon_separated():
    assert LibraryGenesis._clean_authors("Doe, John;Smith, Jane") == "John Doe; Jane Smith"


def test_clean_authors_single():
    assert LibraryGenesis._clean_authors("Single Author") == "Single Author"


def test_clean_authors_empty():
    assert LibraryGenesis._clean_authors("") == ""


def test_clean_authors_with_dates():
    assert LibraryGenesis._clean_authors("Shelley, Mary, 1797-1851") == "Mary Shelley"


# ---------------------------------------------------------------------------
# ID pattern
# ---------------------------------------------------------------------------

def test_id_pattern_valid_md5():
    lg = LibraryGenesis()
    assert lg.id_pattern.match("aa11bb22cc33dd44ee55ff6677889900")


def test_id_pattern_rejects_short():
    lg = LibraryGenesis()
    assert not lg.id_pattern.match("aa11bb22")


def test_id_pattern_rejects_uppercase():
    lg = LibraryGenesis()
    assert not lg.id_pattern.match("AA11BB22CC33DD44EE55FF6677889900")


def test_id_pattern_rejects_traversal():
    lg = LibraryGenesis()
    assert not lg.id_pattern.match("../aa11bb22cc33dd44ee55ff667788")


# ---------------------------------------------------------------------------
# Download resolution
# ---------------------------------------------------------------------------

def test_resolve_extracts_get_link(monkeypatch):
    lg = LibraryGenesis(mirrors=["https://libgen.test"])
    ads_html = _fixture("libgen_ads.html")

    class FakeGetResp:
        content = ads_html
        status_code = 200
        def raise_for_status(self): pass

    class FakeHeadResp:
        url = "https://libgen.test/get.php?md5=aa11bb22cc33dd44ee55ff6677889900&key=TESTKEY123"
        status_code = 200
        headers = {"Content-Disposition": 'filename="book.epub"', "Content-Type": "application/epub+zip"}
        def raise_for_status(self): pass

    monkeypatch.setattr(ds, "_get", lambda url, **kw: FakeGetResp())
    monkeypatch.setattr(ds.requests, "head", lambda url, **kw: FakeHeadResp())

    url, ext = lg.resolve("aa11bb22cc33dd44ee55ff6677889900")
    assert "get.php" in url
    assert ext == "epub"


def test_resolve_no_get_link_raises(monkeypatch):
    lg = LibraryGenesis(mirrors=["https://libgen.test"])

    class FakeGetResp:
        content = b"<html><body>No download links here</body></html>"
        status_code = 200
        headers = {}
        def raise_for_status(self): pass

    monkeypatch.setattr(ds, "_get", lambda url, **kw: FakeGetResp())

    with pytest.raises(ValueError, match="did not offer a download"):
        lg.resolve("aa11bb22cc33dd44ee55ff6677889900")


def test_resolve_html_response_raises(monkeypatch):
    lg = LibraryGenesis(mirrors=["https://libgen.test"])
    ads_html = _fixture("libgen_ads.html")

    class FakeGetResp:
        content = ads_html
        status_code = 200
        def raise_for_status(self): pass

    class FakeHeadResp:
        url = "https://libgen.test/get.php?md5=x&key=y"
        status_code = 200
        headers = {"Content-Type": "text/html"}
        def raise_for_status(self): pass

    monkeypatch.setattr(ds, "_get", lambda url, **kw: FakeGetResp())
    monkeypatch.setattr(ds.requests, "head", lambda url, **kw: FakeHeadResp())

    with pytest.raises(ValueError, match="error page"):
        lg.resolve("aa11bb22cc33dd44ee55ff6677889900")


# ---------------------------------------------------------------------------
# Extension detection
# ---------------------------------------------------------------------------

def test_extension_from_content_disposition():
    headers = {"Content-Disposition": 'attachment; filename="book.epub"'}
    assert LibraryGenesis._extension_from_headers(headers) == "epub"


def test_extension_from_content_type_pdf():
    headers = {"Content-Type": "application/pdf"}
    assert LibraryGenesis._extension_from_headers(headers) == "pdf"


def test_extension_from_content_type_djvu():
    headers = {"Content-Type": "image/vnd.djvu"}
    assert LibraryGenesis._extension_from_headers(headers) == "djvu"


def test_extension_fallback():
    headers = {"Content-Type": "application/octet-stream"}
    assert LibraryGenesis._extension_from_headers(headers) == "pdf"


# ---------------------------------------------------------------------------
# Magic bytes
# ---------------------------------------------------------------------------

def test_magic_bytes_epub():
    assert MAGIC_BYTES["epub"] == b"PK"


def test_magic_bytes_pdf():
    assert MAGIC_BYTES["pdf"] == b"%PDF"


def test_magic_bytes_djvu():
    assert MAGIC_BYTES["djvu"] == b"AT&T"
