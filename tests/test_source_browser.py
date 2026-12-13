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


def test_closing_captures_on_worker_and_only_sends_session_to_local_server():
    api = SourceBrowser(1234, 'test-secret')
    api._window = Mock()
    api._window.get_current_url.return_value = 'http://127.0.0.1:1234/discover?q=plato'
    info = {'url': 'https://zlib.test/s/plato', 'mirrors': ['https://zlib.test'], 'query': 'plato'}
    native_window = Mock()
    native_window.get_current_url.return_value = info['url']
    native_window.get_cookies.return_value = [SimpleCookie('session=secret; Domain=zlib.test; Path=/; Secure')]
    native_window.evaluate_js.side_effect = lambda script: '<html>Search results</html>' if 'outerHTML' in script else 'NativeBrowser/1'
    from webview.event import Event
    native_window.events.closing = Event(native_window, True)
    native_window.events.closed = Event(native_window)
    caller_thread = threading.get_ident()
    capture_threads = []
    post = Mock()
    post.return_value.__enter__ = Mock(return_value=Mock())
    post.return_value.__exit__ = Mock(return_value=False)
    def capture(*args, **kwargs):
        capture_threads.append(threading.get_ident())
        return post(*args, **kwargs)
    get = Mock()
    get.return_value.__enter__ = Mock(return_value=Mock(json=lambda: info))
    get.return_value.__exit__ = Mock(return_value=False)
    def create_window(*args, **kwargs):
        def close_when_ready():
            # Simulate the GUI dispatching close after its handler was installed.
            for _ in range(1000):
                if len(native_window.events.closing):
                    assert native_window.events.closing.set() is True
                    return
                threading.Event().wait(.001)
            pytest.fail('Close handler was never installed')
        threading.Thread(target=close_when_ready, daemon=True).start()
        return native_window
    with patch('source_browser.requests.get', get), patch('source_browser.requests.post', capture):
        with patch('webview.create_window', create_window):
            assert api.connect_source('zlib', 'plato') == {'connected': True}
    assert capture_threads[0] != caller_thread
    assert post.call_args.args[0] == 'http://127.0.0.1:1234/desktop-source/zlib'
    assert post.call_args.kwargs['headers'] == {'X-Apocrypha-Token': 'test-secret'}
    payload = post.call_args.kwargs['json']
    assert payload['cookies'][0]['name'] == 'session'
    assert payload['document'] == '<html>Search results</html>'
