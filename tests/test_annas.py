"""Tests for the Anna's Archive provider in discover_sources."""

import importlib.util
import os
import re
from unittest.mock import MagicMock, patch

import pytest

FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures")

_spec = importlib.util.spec_from_file_location(
    "discover_sources",
    os.path.join(os.path.dirname(__file__), os.pardir, "cps", "discover_sources.py"),
)
ds = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ds)

AnnasArchive = ds.AnnasArchive


def _fixture(name):
    with open(os.path.join(FIXTURES, name), "rb") as f:
        return f.read()


def _make_response(content, status_code=200):
    resp = MagicMock()
    resp.status_code = status_code
    resp.content = content if isinstance(content, bytes) else content.encode()
    resp.raise_for_status = MagicMock()
    if status_code >= 400:
        resp.raise_for_status.side_effect = Exception("HTTP {}".format(status_code))
    return resp


def _parse_fixture(filename="annas_search.html"):
    aa = AnnasArchive(base_url="https://annas.test")
    with patch.object(aa, "_request") as mock_req:
        mock_req.return_value = _make_response(_fixture(filename))
        return aa.search("test query")


# ---------------------------------------------------------------------------
# Search parsing
# ---------------------------------------------------------------------------

def test_parse_search_results_count():
    results = _parse_fixture()
    assert len(results) == 3


def test_parse_first_result_metadata():
    results = _parse_fixture()
    r = results[0]
    assert r["id"] == "aabbccdd00112233aabbccdd00112233"
    assert r["title"] == "Introduction to Testing"
    assert r["author"] == "Jane Smith"
    assert r["year"] == "2019"
    assert r["extension"] == "pdf"
    assert r["size"] == "4.2MB"
    assert r["cover"] == "https://covers.openlibrary.org/b/id/12345-L.jpg"
    assert r["page"] == "https://annas.test/md5/aabbccdd00112233aabbccdd00112233"


def test_parse_html_entities_in_title():
    results = _parse_fixture()
    assert results[1]["title"] == "Advanced & Modern Testing"


def test_parse_umlaut_in_title():
    results = _parse_fixture()
    assert "Einführung" in results[2]["title"]


def test_parse_multiple_authors():
    results = _parse_fixture()
    assert results[1]["author"] == "Bob Jones; Alice Chen"


def test_parse_no_author():
    results = _parse_fixture()
    assert results[2]["author"] == ""


def test_parse_no_cover():
    results = _parse_fixture()
    assert results[1]["cover"] == ""


def test_parse_cover_from_zlib():
    results = _parse_fixture()
    assert "z-lib.gd" in results[2]["cover"]


def test_parse_no_year():
    results = _parse_fixture()
    assert results[1]["year"] == ""


def test_parse_format_epub():
    results = _parse_fixture()
    assert results[1]["extension"] == "epub"


def test_parse_format_djvu():
    results = _parse_fixture()
    assert results[2]["extension"] == "djvu"


def test_deduplication():
    results = _parse_fixture()
    ids = [r["id"] for r in results]
    assert ids.count("aabbccdd00112233aabbccdd00112233") == 1


def test_parse_language():
    results = _parse_fixture()
    assert results[0]["language"] == "English"
    assert results[2]["language"] == "German"


def test_parse_multiple_languages_takes_first():
    results = _parse_fixture()
    assert results[1]["language"] == "English"


# ---------------------------------------------------------------------------
# Metadata line parsing
# ---------------------------------------------------------------------------

def test_meta_full():
    lang, ext, size, year = AnnasArchive._parse_meta(
        "✅ English [en] · PDF · 1.7MB · 2000 · "
        "\U0001f4d8 Book (non-fiction) · \U0001f680/lgli"
    )
    assert lang == "English"
    assert ext == "pdf"
    assert size == "1.7MB"
    assert year == "2000"


def test_meta_no_checkmark():
    lang, ext, size, year = AnnasArchive._parse_meta(
        "French [fr] · EPUB · 890kB"
    )
    assert lang == "French"
    assert ext == "epub"
    assert size == "890kB"
    assert year == ""


def test_meta_empty():
    lang, ext, size, year = AnnasArchive._parse_meta("")
    assert lang == "" and ext == "" and size == "" and year == ""


def test_meta_none():
    lang, ext, size, year = AnnasArchive._parse_meta(None)
    assert lang == "" and ext == "" and size == "" and year == ""


# ---------------------------------------------------------------------------
# ID pattern
# ---------------------------------------------------------------------------

def test_id_pattern_valid():
    assert AnnasArchive.id_pattern.match("aabbccdd00112233aabbccdd00112233")


def test_id_pattern_rejects_short():
    assert not AnnasArchive.id_pattern.match("aabbccdd")


def test_id_pattern_rejects_uppercase():
    assert not AnnasArchive.id_pattern.match("AABBCCDD00112233AABBCCDD00112233")


def test_id_pattern_rejects_nonhex():
    assert not AnnasArchive.id_pattern.match("zzzzzzzz00112233aabbccdd00112233")


# ---------------------------------------------------------------------------
# Download resolution
# ---------------------------------------------------------------------------

def _detail_response():
    return _make_response(b'<html><a href="/slow_download/aabbccdd00112233aabbccdd00112233/7/9">Download</a></html>')


def test_resolve_extracts_download_url():
    aa = AnnasArchive(base_url="https://annas.test")
    with patch.object(aa, "_request") as mock_req:
        mock_req.side_effect = [_detail_response(), _make_response(
            _fixture("annas_slow_download.html")
        )]
        url, ext = aa.resolve("aabbccdd00112233aabbccdd00112233")
    assert "example-cdn.test" in url
    assert "aabbccdd00112233aabbccdd00112233" in url
    assert ext == "pdf"


def test_resolve_no_download_link():
    aa = AnnasArchive(base_url="https://annas.test")
    with patch.object(aa, "_request") as mock_req:
        mock_req.return_value = _make_response(
            b"<html><body><p>No links here</p></body></html>"
        )
        with pytest.raises(ValueError, match="download link"):
            aa.resolve("aabbccdd00112233aabbccdd00112233")


def test_resolve_ignores_annas_links():
    aa = AnnasArchive(base_url="https://annas.test")
    with patch.object(aa, "_request") as mock_req:
        mock_req.side_effect = [_detail_response(), _make_response(
            b'<html><body>'
            b'<a href="https://annas-archive.gl/md5/aabbccdd00112233aabbccdd00112233">View</a>'
            b'<a href="https://cdn.test/aabbccdd00112233aabbccdd00112233/book.epub">Download</a>'
            b'</body></html>'
        )]
        url, ext = aa.resolve("aabbccdd00112233aabbccdd00112233")
    assert "cdn.test" in url
    assert ext == "epub"


# ---------------------------------------------------------------------------
# Extension from URL
# ---------------------------------------------------------------------------

def test_extension_pdf():
    assert AnnasArchive._extension_from_url(
        "https://cdn.test/path/book.pdf"
    ) == "pdf"


def test_extension_epub():
    assert AnnasArchive._extension_from_url(
        "https://cdn.test/path/book.epub"
    ) == "epub"


def test_extension_djvu():
    assert AnnasArchive._extension_from_url(
        "https://cdn.test/path/book.djvu"
    ) == "djvu"


def test_extension_unknown_defaults_pdf():
    assert AnnasArchive._extension_from_url(
        "https://cdn.test/path/noext"
    ) == "pdf"


def test_extension_long_path():
    assert AnnasArchive._extension_from_url(
        "https://cdn.test/d4/y/anon/s/12345/200/g4/lib/306000/abc123~/tok/annas-arch.pdf"
    ) == "pdf"


# ---------------------------------------------------------------------------
# DDoS-Guard detection
# ---------------------------------------------------------------------------

def test_ddos_guard_raises():
    aa = AnnasArchive(base_url="https://annas.test")
    resp = MagicMock()
    resp.status_code = 403
    resp.content = b"Checking your browser before accessing annas-archive.gl"
    resp.raise_for_status = MagicMock()
    with patch.object(aa._session, "get", return_value=resp):
        with pytest.raises(ValueError, match="browser verification"):
            aa._request("/search")


def test_non_ddos_403_raises_normally():
    aa = AnnasArchive(base_url="https://annas.test")
    resp = MagicMock()
    resp.status_code = 403
    resp.content = b"Forbidden"
    resp.raise_for_status = MagicMock(
        side_effect=Exception("403 Forbidden")
    )
    with patch.object(aa._session, "get", return_value=resp):
        with pytest.raises(Exception, match="403"):
            aa._request("/search")


# ---------------------------------------------------------------------------
# Empty / edge cases
# ---------------------------------------------------------------------------

def test_empty_query():
    aa = AnnasArchive(base_url="https://annas.test")
    assert aa.search("") == []
    assert aa.search("   ") == []


def test_no_results_page():
    aa = AnnasArchive(base_url="https://annas.test")
    with patch.object(aa, "_request") as mock_req:
        mock_req.return_value = _make_response(
            b"<html><body><p>No results found.</p></body></html>"
        )
        results = aa.search("xyznonexistent")
    assert results == []
