"""Regressions for real provider failure modes and native session hand-off."""

import importlib.util
import io
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
import requests

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('session_sources', ROOT / 'cps/discover_sources.py')
ds = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ds)


def response(body=b'', status=200, url='https://source.test/file.pdf', headers=None):
    r = requests.Response()
    r.status_code = status
    r.url = url
    r._content = body
    r.headers.update(headers or {})
    return r


@pytest.mark.parametrize('body,status', [
    (b'<title>DDoS-Guard</title>', 403),
    (b'<title>Verifying your browser | DiamWall</title>', 513),
    (b'<html>Checking your browser</html>', 200),
    (b'<title>Just a moment...</title><script src="/cdn-cgi/challenge-platform"></script>', 503),
])
def test_challenge_pages_are_not_empty_searches(body, status):
    source = ds.ZLibrary(base_url='https://source.test')
    with patch.object(source._session, 'get', return_value=response(body, status)):
        with pytest.raises(ValueError, match='browser verification'):
            source.search('plato')


def test_fallback_skips_placeholder_and_remembers_working_mirror():
    source = ds.LibraryGenesis(mirrors=['https://first.test', 'https://second.test'])
    fixture = (ROOT / 'tests/fixtures/libgen_search.html').read_bytes().replace(b'<tbody>', b'').replace(b'</tbody>', b'')
    with patch.object(source._session, 'get', side_effect=[
        response(b'<title>Welcome to nginx!</title>'), response(fixture), response(fixture),
    ]) as get:
        assert len(source.search('plato')) == 3
        assert len(source.search('aristotle')) == 3
        assert get.call_args_list[-1].args[0].startswith('https://second.test/')


def test_reachable_verification_mirror_preferred_to_down_mirror():
    source = ds.ZLibrary()
    with patch.object(source._session, 'get', side_effect=[
        response(status=503), response(b'Verifying your browser | DiamWall', 513),
        response(status=503), response(status=503),
    ]):
        with pytest.raises(ValueError, match='browser verification'):
            source.search('plato')
    assert source._connect_base == 'https://z-lib.sk'


def test_cookie_import_is_domain_scoped_and_browser_snapshot_avoids_second_challenge():
    source = ds.ZLibrary(base_url='https://zlib.test')
    document = (ROOT / 'tests/fixtures/zlib_search.html').read_text()
    source.connect_browser('https://zlib.test', [
        {'name': 'session', 'value': 'secret', 'domain': '.zlib.test'},
        {'name': 'foreign', 'value': 'reject', 'domain': '.other.test'},
        {'name': 'suffix', 'value': 'reject', 'domain': '.test'},
    ], 'NativeBrowser/1', 'plato', document)
    assert source._session.cookies.get_dict() == {'session': 'secret'}
    assert source._session.headers['User-Agent'] == 'NativeBrowser/1'
    with patch.object(source._session, 'get', side_effect=AssertionError('Should use native snapshot')):
        assert len(source.search('plato')) == 4
    with patch.object(source._session, 'get', return_value=response(b'<html>No results</html>')) as get:
        assert source.search('aristotle') == []
        get.assert_called_once()


def test_snapshot_expires():
    source = ds.AnnasArchive(base_url='https://annas.test')
    document = (ROOT / 'tests/fixtures/annas_search.html').read_text()
    source.connect_browser('https://annas.test', [], 'Browser', 'plato', document)
    with patch.object(ds.time, 'monotonic', return_value=source._browser_search[1] + 121):
        with patch.object(source._session, 'get', return_value=response(b'<html>No results</html>')) as get:
            assert source.search('plato') == []
            get.assert_called_once()


def test_snapshot_cannot_be_a_challenge():
    source = ds.AnnasArchive(base_url='https://annas.test')
    with pytest.raises(ValueError, match='verification'):
        source.connect_browser('https://annas.test', [], '', 'plato', '<title>DDoS-Guard</title>')
    assert source._browser_search is None


def test_unknown_browser_domain_rejected():
    with pytest.raises(ValueError, match='domain'):
        ds.AnnasArchive().connect_browser('https://other.test', [], '')


def test_annas_comment_cards_and_nested_metadata():
    source = ds.AnnasArchive(base_url='https://annas.test')
    document = (ROOT / 'tests/fixtures/annas_search.html').read_bytes()
    document = document.replace(b'English [en]', b'<span>English [en]</span>')
    document = b'<html><body><!--' + document + b'--></body></html>'
    with patch.object(source._session, 'get', return_value=response(document)):
        results = source.search('plato')
    assert len(results) == 3
    assert results[0]['language'] == 'English'
    assert results[0]['publisher'] == 'Example Press, London, 2019'


def test_annas_uses_advertised_download_paths_and_no_md5_required_in_filename():
    source = ds.AnnasArchive(base_url='https://annas.test')
    book = 'a' * 32
    path = '/slow_download/' + book + '/42/17'
    with patch.object(source, '_request', side_effect=[
        response(('<a href="' + path + '">Slow server</a>').encode()),
        response(b'<a href="https://cdn.test/book.epub">Download</a>'),
    ]) as get:
        assert source.resolve(book) == ('https://cdn.test/book.epub', 'epub')
        assert [c.args[0] for c in get.call_args_list] == ['/md5/' + book, path]


def test_zlib_cards_without_numeric_ids_are_not_deduplicated_together():
    source = ds.ZLibrary(base_url='https://zlib.test')
    document = (ROOT / 'tests/fixtures/zlib_search.html').read_bytes()
    import re
    document = re.sub(rb' id="\d+"', b'', document)
    with patch.object(source._session, 'get', return_value=response(document)):
        results = source.search('plato')
    assert len(results) == 5


def test_download_checks_status_and_closes_response():
    source = ds.ZLibrary(base_url='https://zlib.test')
    head = response(status=404)
    head.close = Mock()
    with patch.object(source._session, 'head', return_value=head):
        with pytest.raises(requests.HTTPError):
            source.resolve('abc.pdf')
    head.close.assert_called_once()


def test_head_not_supported_falls_back_to_streamed_get():
    source = ds.ZLibrary(base_url='https://zlib.test')
    head = response(status=405)
    head.close = Mock()
    get = response(headers={'Content-Type': 'application/pdf'})
    get.close = Mock()
    with patch.object(source._session, 'head', return_value=head):
        with patch.object(source._session, 'get', return_value=get) as request:
            assert source.resolve('abc.pdf') == ('https://source.test/file.pdf', 'pdf')
    assert request.call_args.kwargs['stream'] is True
    head.close.assert_called_once()
    get.close.assert_called_once()


def test_failed_source_does_not_hide_successful_results_or_expose_urls():
    good = Mock(name='good')
    good.name = 'Good source'
    good.search.return_value = [{'id': '1', 'title': 'Plato'}]
    bad = Mock(name='bad')
    bad.name = 'Bad source'
    bad.search.side_effect = requests.HTTPError('secret token in URL', response=response(status=513))
    errors = {}
    with patch.object(ds, 'SOURCES', {'good': good, 'bad': bad}):
        results, failed = ds.search('plato', errors=errors)
    assert results[0]['source'] == 'good'
    assert failed == ['Bad source']
    assert errors == {'bad': 'The source returned HTTP 513.'}


def test_empty_provider_document_is_a_failure_not_uncaught_server_error():
    source = ds.ZLibrary(base_url='https://zlib.test')
    with patch.object(source._session, 'get', return_value=response()):
        with patch.object(ds, 'SOURCES', {'zlib': source}):
            errors = {}
            assert ds.search('plato', errors=errors) == ([], ['Z-Library'])
    assert errors['zlib'] == 'The source returned an empty or invalid page.'


def test_book_id_must_match_entire_string():
    with pytest.raises(ValueError, match='Unknown book'):
        ds.download('zlib', 'abc.pdf\n', io.BytesIO())


def test_annas_one_outer_wrapper_can_hold_multiple_records():
    source = ds.AnnasArchive(base_url='https://annas.test')
    document = (ROOT / 'tests/fixtures/annas_search.html').read_bytes()
    document = document.replace(b'class="js-aarecord-list-outer"', b'class="record"')
    document = b'<div class="js-aarecord-list-outer">' + document + b'</div>'
    with patch.object(source._session, 'get', return_value=response(document)):
        books = source.search('plato')
    assert len(books) == 3
    assert books[0]['title'] == 'Introduction to Testing'
    assert books[1]['title'] == 'Advanced & Modern Testing'
    assert books[0]['author'] == 'Jane Smith'
    assert books[1]['author'] == 'Bob Jones; Alice Chen'


def test_verified_catalogue_can_keep_protection_scripts():
    source = ds.ZLibrary(base_url='https://zlib.test')
    document = (ROOT / 'tests/fixtures/zlib_search.html').read_bytes()
    document = document.replace(b'<html>', b'<html><head><title>Book search</title><script src="diamwall.js"></script></head>')
    with patch.object(source._session, 'get', return_value=response(document)):
        assert len(source.search('plato')) == 4


def test_cover_fetch_does_not_navigate_connected_browser():
    source = ds.LibraryGenesis(mirrors=['https://libgen.test'])
    source._browser_request = Mock(side_effect=AssertionError('Image cannot navigate browser'))
    image = response(b'jpeg', headers={'Content-Type': 'image/jpeg'})
    with patch.object(ds, 'SOURCES', {'libgen': source}), patch.object(ds.requests, 'get', return_value=image) as get:
        assert ds.fetch_cover('libgen:covers/book.jpg') == (b'jpeg', 'image/jpeg')
    get.assert_called_once()
    source._browser_request.assert_not_called()


def test_annas_lazy_cards_without_repeated_outer_wrapper():
    source = ds.AnnasArchive(base_url='https://annas.test')
    document = (ROOT / 'tests/fixtures/annas_search.html').read_bytes()
    document = document.replace(b'class="js-aarecord-list-outer"', b'class="record"')
    # Remove nested fixture comments before putting rows in one lazy comment.
    import re
    document = re.sub(rb'<!--.*?-->', b'', document, flags=re.S)
    document = b'<div class="js-aarecord-list-outer"><!--' + document + b'--></div>'
    with patch.object(source._session, 'get', return_value=response(document)):
        assert len(source.search('plato')) == 3


def test_one_crashing_source_does_not_hide_the_others(monkeypatch):
    from cps import discover_sources as ds

    class Broken:
        name = "Broken"

        def search(self, query):
            raise KeyError("layout changed")

    class Fine:
        name = "Fine"

        def search(self, query):
            return [{"id": "1", "title": "T", "author": "A"}]

    monkeypatch.setattr(ds, "SOURCES", {"broken": Broken(), "fine": Fine()})
    errors = {}
    results, failed = ds.search("x", errors=errors)
    assert [b["title"] for b in results] == ["T"]
    assert failed == ["Broken"] and "broken" in errors


def test_failed_connect_keeps_the_working_session():
    import pytest
    from cps import discover_sources as ds

    source = ds.AnnasArchive("https://annas-archive.gl")
    source.connect_browser("https://annas-archive.gl",
                           [{"name": "c", "value": "v", "domain": "annas-archive.gl"}], "UA")
    with pytest.raises(ValueError):
        source.connect_browser("https://annas-archive.gl", [], "UA", "q",
                               "<html><title>Just a moment...</title></html>")
    assert source._session.cookies.get("c") == "v"


def test_invalid_cookie_import_leaves_previous_session_intact():
    source = ds.ZLibrary(base_url="https://zlib.test")
    source.connect_browser("https://zlib.test", [{"name": "session", "value": "valid"}], "UA")
    with pytest.raises(ValueError, match="Invalid source session"):
        source.connect_browser("https://zlib.test", [{"name": "session"}], "Other UA")
    assert source._session.cookies.get_dict() == {"session": "valid"}
    assert source._session.headers["User-Agent"] == "UA"


def test_native_navigation_refreshes_download_session_cookies():
    source = ds.WeLib(base_url="https://welib.test")
    res = response(b"<html>Results</html>", url="https://welib.test/search?q=plato")
    res._apocrypha_cookies = [{"name": "session", "value": "refreshed", "domain": "welib.test"},
                             {"name": "foreign", "value": "no", "domain": "other.test"}]
    source.connect_browser("https://welib.test", [], "UA", browser_request=Mock(return_value=res))
    source._request("/search", params={"q": "plato"})
    assert source._session.cookies.get_dict() == {"session": "refreshed"}


def test_libgen_connection_retains_verification_mirror():
    source = ds.LibraryGenesis(mirrors=["https://first.test", "https://second.test"])
    with patch.object(ds.requests, "get", side_effect=lambda url, **kw: response(
            b"<title>Verify you are human</title>" if "first" in url else b"<title>Welcome to nginx!</title>")):
        urls = source.connection_urls("plato")
    assert len(urls) == 1 and urls[0].startswith("https://first.test/")


def test_annas_reports_actual_shutdown_notice_on_search_404():
    source = ds.AnnasArchive()
    missing = response(status=404)
    notice = response(b"<p>The end of Anna's Archive. We are locked out of our servers.</p>")
    with patch.object(source._session, "get", side_effect=[missing, notice]):
        with pytest.raises(ValueError, match="shutdown notice"):
            source.search("plato")
