"""WeLib's public catalogue cards and verification flow."""
import importlib.util
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from source_browser import matches_search, page_problem

spec = importlib.util.spec_from_file_location(
    "discover_sources", Path(__file__).resolve().parents[1] / "cps/discover_sources.py")
ds = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ds)

MD5 = "0123456789abcdef0123456789abcdef"
CARD = f"""
<div class="book-card rounded-lg">
  <a href="/md5/{MD5}"><img data-title="Example" src="/covers/a.jpg"></a>
  <a href="/md5/{MD5}"><h2>Example &amp; Essays</h2></a>
  <p><i class="icon-[mingcute--user-edit-line]"></i><a href="/search?q=Author">Jane Doe</a></p>
  <div class="overflow-x-auto whitespace-nowrap">
    <span class="uppercase">epub · PDF</span><span>· English</span>
    <span>· 1921</span><span>· 11.3 MB</span>
  </div>
  <span data-md5="{MD5}" data-ext="EPUB"></span>
</div>
"""


def response(document):
    res = Mock()
    res.content = document.encode()
    return res


def test_search_parses_cards_and_deduplicates():
    provider = ds.WeLib()
    query = "978-1-234"
    with patch.object(provider, "_request", return_value=response("<html><meta charset=utf-8>" + CARD * 2 + "</html>")) as req:
        result = provider.search(query)
    req.assert_called_once_with("/search", params={"q": query})
    assert result == [{
        "id": MD5 + ".epub", "title": "Example & Essays", "author": "Jane Doe",
        "cover": "https://welib.gl/covers/a.jpg", "page": "https://welib.gl/md5/" + MD5,
        "extension": "epub", "size": "11.3 MB", "year": "1921", "language": "English",
    }]


def test_verification_is_not_an_empty_search():
    res = response("<title>Verify you are human by completing the action below. - WeLib</title>")
    with pytest.raises(ValueError, match="browser verification"):
        ds._check_page(res)
    assert page_problem({"title": "Verify you are human by completing the action below. - WeLib"}) == "verification"


def test_browser_search_matches_exact_query():
    assert matches_search("https://welib.gl/search?q=978-1-234", "welib", "978-1-234")
    assert not matches_search("https://welib.gl/search?q=other", "welib", "978-1-234")


def test_resolve_only_advertised_same_origin_download():
    provider = ds.WeLib()
    path = "/auto_download/" + MD5 + "/1/2"
    doc = f'<a href="https://other.invalid{path}">Fake</a><a href="{path}">Download</a>'
    with patch.object(provider, "_request", return_value=response(doc)) as req:
        assert provider.resolve(MD5 + ".epub") == ("https://welib.gl" + path, "epub")
    req.assert_called_once_with("/md5/" + MD5)


def test_no_download_link_is_reported():
    provider = ds.WeLib()
    with patch.object(provider, "_request", return_value=response("<html>Sign in</html>")):
        with pytest.raises(ValueError, match="did not provide"):
            provider.resolve(MD5 + ".epub")


def test_source_registered():
    assert isinstance(ds.SOURCES["welib"], ds.WeLib)
