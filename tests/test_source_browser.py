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
        view.window.hide.assert_called_once()
        raise ValueError('Mirror unavailable')
    with patch.object(api, '_snapshot', side_effect=fail):
        assert api._on_closing(view) is False
        assert view.done.wait(2)
    assert view.result == {'error': 'Mirror unavailable'}
