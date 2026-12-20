"""Exercise native session capture without requiring a platform GUI toolkit."""

import threading
from http.cookies import SimpleCookie
from unittest.mock import Mock, patch

import pytest

from source_browser import SourceBrowser, matches_search


@pytest.mark.parametrize('url,source,query,expected', [
    ('https://annas.test/search?q=plato&check=1', 'annas', 'plato', True),
    ('https://annas.test/login?q=plato', 'annas', 'plato', False),
    ('https://zlib.test/s/plato%20works', 'zlib', 'plato works', True),
    ('https://zlib.test/s/aristotle', 'zlib', 'plato', False),
    ('https://libgen.test/index.php?req=plato', 'libgen', 'plato', True),
])
def test_only_requested_search_is_cached(url, source, query, expected):
    assert matches_search(url, source, query) is expected


def test_api_refuses_external_main_window():
    api = SourceBrowser(1234, 'test-secret')
    api._window = Mock()
    api._window.get_current_url.return_value = 'https://other.test/discover'
    with patch('source_browser.requests.get', side_effect=AssertionError('No IPC allowed')):
        assert 'error' in api.connect_source('annas', 'plato')


def test_closing_keeps_browser_alive_when_cookie_export_fails():
    from source_browser import _View
    info = {'url': 'https://zlib.test/s/plato', 'mirrors': ['https://zlib.test'], 'query': 'plato'}
    api = SourceBrowser(1234, 'test-secret')
    view = _View('zlib', info)
    view.window = Mock()
    view.window.get_cookies.side_effect = RuntimeError('WKWebView cookie API unavailable')
    snapshot = {'url': info['url'], 'title': 'Books', 'document': '<html>Search results</html>',
                'ready': 'complete', 'user_agent': 'NativeBrowser/1', 'count': 4}
    with patch.object(api, '_snapshot', return_value=snapshot), patch.object(api, '_post') as post:
        api._capture(view)
    assert view.result == {'connected': True}
    assert view.connecting is False
    assert post.call_args.args[0] == '/desktop-source/zlib'
    payload = post.call_args.args[1]
    assert payload['browser_transport'] is True
    assert payload['cookies'] == []
    view.window.hide.assert_called_once()
    view.window.destroy.assert_not_called()


def test_stale_mirror_switches_to_next_candidate():
    from source_browser import _View
    info = {'url': 'https://bad.test/s/plato', 'mirrors': ['https://bad.test', 'https://good.test'],
            'candidates': ['https://bad.test/s/plato', 'https://good.test/s/plato'], 'query': 'plato'}
    api = SourceBrowser(1234, 'test-secret')
    view = _View('zlib', info)
    view.window = Mock()
    view.window.evaluate_js.return_value = {'title': 'Welcome to nginx!', 'url': info['url']}
    api._skip_placeholder(view)
    view.window.load_url.assert_called_once_with('https://good.test/s/plato')


def test_verified_results_with_protection_scripts_are_valid():
    from source_browser import page_problem
    assert page_problem({'title': 'Book search', 'url': 'https://zlib.test/s/plato',
                         'document': '<script src="diamwall.js"></script>'}) is None


def test_close_hides_window_even_when_capture_fails():
    from source_browser import _View
    api = SourceBrowser(1234, 'test-secret')
    view = _View('libgen', {})
    view.window = Mock()
    def fail(_):
        view.window.hide.assert_not_called()
        raise ValueError('Mirror unavailable')
    with patch.object(api, '_snapshot', side_effect=fail):
        assert api._on_closing(view) is False
        assert view.done.wait(2)
    assert view.result == {'error': 'Mirror unavailable'}
    view.window.hide.assert_called_once()
    assert not view.connecting


def test_login_landing_page_recovers_original_query_before_capture():
    from source_browser import _View
    origin = "https://welib.test"
    info = {"url": origin + "/search?q=plato", "mirrors": [origin], "query": "plato"}
    view = _View("welib", info)
    view.window = Mock()
    view.window.get_cookies.return_value = []
    api = SourceBrowser(1234, "test-secret")
    with patch.object(api, "_snapshot", return_value={"url": origin + "/account", "title": "Account"}), \
         patch.object(api, "_navigate", return_value={"url": info["url"], "title": "Books", "document": "<html>Results</html>"}) as nav, \
         patch.object(api, "_post") as post:
        api._capture(view)
    nav.assert_called_once_with(view, info["url"])
    assert view.result == {"connected": True}
    assert post.call_args.args[1]["query"] == "plato"
    view.window.hide.assert_called_once()


def test_stale_search_and_different_book_are_not_same_navigation():
    assert not SourceBrowser._same_navigation("https://source.test/search?q=new", "https://source.test/search?q=old")
    assert not SourceBrowser._same_navigation("https://source.test/md5/one", "https://source.test/md5/two")
    assert SourceBrowser._same_navigation("https://source.test/search?q=Plato", "https://source.test/search?q=Plato&extra=1")


def test_reverification_does_not_open_untracked_window():
    from source_browser import _View
    api = SourceBrowser(1234, "test-secret")
    view = _View("welib", {"mirrors": ["https://welib.test"]})
    view.connecting = False
    view.window = Mock()
    api._views["welib"] = view
    job = {"source": "welib", "url": "https://welib.test/search?q=plato", "id": "request-id"}
    with patch.object(api, "_navigate", return_value={"url": job["url"], "title": "Verify you are human"}), \
         patch.object(api, "_post") as post:
        api._execute(job)
    view.window.show.assert_not_called()
    assert "Connect source" in post.call_args.args[1]["result"]["error"]


def test_navigation_accepts_normalized_libgen_filters_not_stale_query():
    assert SourceBrowser._same_navigation("https://libgen.test/index.php?req=Plato&res=25",
                                          "https://libgen.test/index.php?req=Plato")
    assert not SourceBrowser._same_navigation("https://libgen.test/index.php?req=Plato&res=25",
                                              "https://libgen.test/index.php?req=Aristotle")
