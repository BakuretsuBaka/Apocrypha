"""Tests for the Z-Library provider in discover_sources."""

import importlib.util
import os
from unittest.mock import MagicMock, patch

import requests

import pytest

FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures")

_spec = importlib.util.spec_from_file_location(
    "discover_sources",
    os.path.join(os.path.dirname(__file__), os.pardir, "cps", "discover_sources.py"),
)
ds = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ds)

ZLibrary = ds.ZLibrary


def _fixture(name):
    with open(os.path.join(FIXTURES, name), "rb") as f:
        return f.read()


def _make_response(content, status_code=200, url="", content_type=""):
    resp = MagicMock()
    resp.status_code = status_code
    resp.content = content if isinstance(content, bytes) else content.encode()
    resp.url = url or "https://zlib.test/"
    resp.headers = {"Content-Type": content_type} if content_type else {}
    resp.raise_for_status = MagicMock()
    if status_code >= 400:
        resp.raise_for_status.side_effect = Exception("HTTP {}".format(status_code))
    return resp


def _parse_fixture(filename="zlib_search.html"):
    zl = ZLibrary(base_url="https://zlib.test")
    with patch.object(zl, "_request") as mock_req:
        mock_req.return_value = _make_response(_fixture(filename))
        return zl.search("test query")


# ---------------------------------------------------------------------------
# Search parsing
# ---------------------------------------------------------------------------

def test_parse_search_results_count():
    results = _parse_fixture()
    assert len(results) == 4


def test_parse_first_result():
    results = _parse_fixture()
    r = results[0]
    assert r["title"] == "Aristotle- Nicomachean Ethics"
    assert r["author"] == "Aristotle"
    assert r["extension"] == "pdf"
    assert r["size"] == "1.92 MB"
    assert r["id"] == "q9BglMXWwL.pdf"
    assert r["page"] == "https://zlib.test/book/yqvBz0LGv1/aristotle-nicomachean-ethics.html"


def test_parse_full_metadata():
    results = _parse_fixture()
    r = results[1]
    assert r["title"] == "The Complete Works of Aristotle (The Revised Oxford Translation)"
    assert r["author"] == "Aristotle; Jonathan Barnes (Editor)"
    assert r["year"] == "1984"
    assert r["publisher"] == "Princeton University Press"
    assert r["language"] == "English"
    assert r["extension"] == "pdf"
    assert r["size"] == "4.70 MB"
    assert "covers.cdn-zlib.test" in r["cover"]


def test_parse_no_cover():
    results = _parse_fixture()
    assert results[2]["cover"] == ""


def test_parse_cover_not_exists_hidden():
    results = _parse_fixture()
    assert results[0]["cover"] == ""


def test_parse_epub_extension():
    results = _parse_fixture()
    assert results[2]["extension"] == "epub"


def test_parse_azw3_extension():
    results = _parse_fixture()
    assert results[3]["extension"] == "azw3"


def test_parse_html_entities_in_title():
    results = _parse_fixture()
    assert "Prüfungen" in results[3]["title"]


def test_parse_html_entities_in_author():
    results = _parse_fixture()
    assert "Müller" in results[3]["author"]


def test_parse_missing_year():
    results = _parse_fixture()
    assert results[0]["year"] == ""


def test_parse_missing_publisher():
    results = _parse_fixture()
    assert results[0]["publisher"] == ""


def test_parse_language_capitalized():
    results = _parse_fixture()
    assert results[3]["language"] == "German"


def test_parse_missing_language():
    results = _parse_fixture()
    assert results[0]["language"] == ""


def test_deduplication():
    results = _parse_fixture()
    ids_with_2028343 = [r for r in results if "q9BglMXWwL" in r["id"]]
    assert len(ids_with_2028343) == 1


def test_publisher_html_entity():
    results = _parse_fixture()
    assert results[3]["publisher"] == "Test & Sons"


# ---------------------------------------------------------------------------
# ID pattern
# ---------------------------------------------------------------------------

def test_id_pattern_valid():
    assert ZLibrary.id_pattern.match("q9BglMXWwL.pdf")


def test_id_pattern_valid_epub():
    assert ZLibrary.id_pattern.match("YywJmxD7BD.epub")


def test_id_pattern_rejects_no_extension():
    assert not ZLibrary.id_pattern.match("q9BglMXWwL")


def test_id_pattern_rejects_empty():
    assert not ZLibrary.id_pattern.match("")


def test_id_pattern_rejects_path_traversal():
    assert not ZLibrary.id_pattern.match("../etc/passwd.pdf")


def test_id_pattern_rejects_slashes():
    assert not ZLibrary.id_pattern.match("abc/def.pdf")


# ---------------------------------------------------------------------------
# Download resolution
# ---------------------------------------------------------------------------

def test_resolve_returns_url_and_extension():
    zl = ZLibrary(base_url="https://zlib.test")
    resp = _make_response(b"", url="https://cdn.test/file.pdf",
                          content_type="application/pdf")
    with patch.object(zl._session, "head", return_value=resp):
        url, ext = zl.resolve("q9BglMXWwL.pdf")
    assert url == "https://cdn.test/file.pdf"
    assert ext == "pdf"


def test_resolve_login_redirect():
    zl = ZLibrary(base_url="https://zlib.test")
    resp = _make_response(b"", url="https://zlib.test/login?redirect=%2Fdl%2Fabc",
                          content_type="text/html")
    with patch.object(zl._session, "head", return_value=resp):
        with pytest.raises(ValueError, match="free account"):
            zl.resolve("q9BglMXWwL.pdf")


def test_resolve_html_response():
    zl = ZLibrary(base_url="https://zlib.test")
    resp = _make_response(b"", url="https://zlib.test/dl/abc",
                          content_type="text/html; charset=utf-8")
    with patch.object(zl._session, "head", return_value=resp):
        with pytest.raises(ValueError, match="free account"):
            zl.resolve("q9BglMXWwL.pdf")


def test_resolve_browser_check():
    zl = ZLibrary(base_url="https://zlib.test")
    resp = _make_response(b"", url="https://zlib.test/dl/abc",
                          content_type="")
    resp.status_code = 503
    resp.raise_for_status.side_effect = requests.HTTPError(response=resp)
    with patch.object(zl._session, "head", return_value=resp):
        with pytest.raises(requests.HTTPError):
            zl.resolve("q9BglMXWwL.pdf")


# ---------------------------------------------------------------------------
# DDoS-Guard detection
# ---------------------------------------------------------------------------

def test_ddos_guard_403():
    zl = ZLibrary(base_url="https://zlib.test")
    resp = MagicMock()
    resp.status_code = 403
    resp.content = b"Checking your browser before accessing z-library.sk"
    resp.raise_for_status = MagicMock()
    with patch.object(zl._session, "get", return_value=resp):
        with pytest.raises(ValueError, match="browser verification"):
            zl._request("/s/test")


def test_ddos_guard_503():
    zl = ZLibrary(base_url="https://zlib.test")
    resp = MagicMock()
    resp.status_code = 503
    resp.content = b"<html>DDoS protection by</html>"
    resp.raise_for_status = MagicMock()
    with patch.object(zl._session, "get", return_value=resp):
        with pytest.raises(ValueError, match="browser verification"):
            zl._request("/s/test")


def test_non_ddos_403():
    zl = ZLibrary(base_url="https://zlib.test")
    resp = MagicMock()
    resp.status_code = 403
    resp.content = b"Forbidden"
    resp.raise_for_status = MagicMock(side_effect=Exception("403"))
    with patch.object(zl._session, "get", return_value=resp):
        with pytest.raises(Exception, match="403"):
            zl._request("/s/test")


# ---------------------------------------------------------------------------
# Stream method
# ---------------------------------------------------------------------------

def test_stream_returns_response():
    zl = ZLibrary(base_url="https://zlib.test")
    resp = MagicMock()
    resp.raise_for_status = MagicMock()
    with patch.object(zl._session, "get", return_value=resp) as mock_get:
        result = zl.stream("https://cdn.test/file.pdf")
    assert result is resp
    mock_get.assert_called_once()
    resp.raise_for_status.assert_called_once()


# ---------------------------------------------------------------------------
# Empty / edge cases
# ---------------------------------------------------------------------------

def test_empty_query():
    zl = ZLibrary(base_url="https://zlib.test")
    assert zl.search("") == []
    assert zl.search("   ") == []


def test_no_results_page():
    zl = ZLibrary(base_url="https://zlib.test")
    with patch.object(zl, "_request") as mock_req:
        mock_req.return_value = _make_response(
            b"<html><body><div id='searchResultBox'><p>No results</p></div></body></html>"
        )
        results = zl.search("xyznonexistent")
    assert results == []


def test_card_without_download_skipped():
    zl = ZLibrary(base_url="https://zlib.test")
    with patch.object(zl, "_request") as mock_req:
        mock_req.return_value = _make_response(
            b'<html><body><z-bookcard id="1" download="" extension="pdf">'
            b'<div slot="title">No DL</div></z-bookcard></body></html>'
        )
        results = zl.search("test")
    assert results == []
