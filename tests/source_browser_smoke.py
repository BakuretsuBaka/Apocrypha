"""Real webview -> authenticated IPC -> provider -> second browser search.

Run under xvfb on Linux, or with QT_QPA_PLATFORM=offscreen. No external source,
account, cookies, or personal data are used by this local fixture.
"""

import os
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from flask import Flask, request, jsonify
from werkzeug.serving import make_server
import webview

from cps import csrf, discover_sources as ds
from cps.desktop_login import desktop
from source_browser import SourceBrowser


def start(app):
    server = make_server('127.0.0.1', 0, app, threaded=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, 'http://127.0.0.1:{}'.format(server.server_port)


bad = Flask('placeholder')
@bad.route('/s/<query>')
def placeholder(query):
    return '<html><title>Welcome to nginx!</title><body>Unconfigured mirror</body></html>'

catalogue = Flask('catalogue')
@catalogue.route('/s/<query>')
def search(query):
    # Requests cannot use this catalogue. It must remain in the native browser.
    if 'Apocrypha/' in request.headers.get('User-Agent', ''):
        return '<title>Verifying your browser | DiamWall</title>', 513
    return '''<html><title>Books</title><body><div id="searchResultBox"></div>
      <script>/* a legitimate page can retain a diamwall script reference */
      setTimeout(function() {
        document.getElementById('searchResultBox').innerHTML = %s;
      }, 100);</script></body></html>''' % __import__('json').dumps(''.join(
          '<z-bookcard id="{i}" download="/dl/book{i}" extension="pdf">'
          '<div slot="title">{q} result {i}</div><div slot="author">Test author</div></z-bookcard>'
          .format(i=i, q=query) for i in (1, 2)))

@catalogue.route('/search')
def search_md5():
    query = request.args.get('q', '')
    # The shared endpoint exercises Anna's lazy commented cards and WeLib's
    # native cards without real accounts or external services.
    if 'welib' in query:
        return ('<html><title>Books</title><body>'
                '<div class="book-card"><a href="/md5/0123456789abcdef0123456789abcdef">'
                '<h2>' + query + '</h2></a></div></body></html>')
    fixture = (Path(__file__).parent / 'fixtures' / 'annas_search.html').read_text()
    return '<html><title>Books</title><body><!--' + fixture.replace('-->', '').replace('<!--', '') + '--></body></html>'

@catalogue.route('/index.php')
def libgen_search():
    return (Path(__file__).parent / 'fixtures' / 'libgen_search.html').read_text()

@catalogue.route('/book/1')
def detail():
    return '<html><title>Book details</title><body><a href="/dl/book1">Download</a></body></html>'

bad_server, bad_origin = start(bad)
source_server, source_origin = start(catalogue)
source = ds.ZLibrary(base_url=bad_origin)
source._mirrors.append(source_origin)
ds.SOURCES['zlib'] = source
ds.SOURCES['annas'] = ds.AnnasArchive(base_url=source_origin)
ds.SOURCES['welib'] = ds.WeLib(base_url=source_origin)
ds.SOURCES['libgen'] = ds.LibraryGenesis(mirrors=[source_origin])
os.environ['APOCRYPHA_DESKTOP'] = '1'
os.environ['APOCRYPHA_TOKEN'] = 'native-smoke-secret'
app = Flask('library')
app.config['SECRET_KEY'] = 'local-test'
csrf.init_app(app)
app.register_blueprint(desktop)
@app.route('/discover')
def discover():
    return '<html><title>Library</title><body>Find books</body></html>'
@app.route('/results')
def results():
    return jsonify(source.search(request.args.get('q', '')))

# Use the actual desktop Tornado adapter: the query request must not block IPC.
from tornado.httpserver import HTTPServer
from tornado.ioloop import IOLoop
from tornado.netutil import bind_sockets
from cps.tornado_wsgi import MyWSGIContainer
sockets = bind_sockets(0, '127.0.0.1')
port = sockets[0].getsockname()[1]
loop = IOLoop()
container = MyWSGIContainer(app)
ready = threading.Event()
def serve_library():
    loop.make_current()
    http = HTTPServer(container)
    http.add_sockets(sockets)
    ready.set()
    loop.start()
    http.stop()
threading.Thread(target=serve_library, daemon=True).start()
assert ready.wait(5)
origin = 'http://127.0.0.1:{}'.format(port)
api = SourceBrowser(port, 'native-smoke-secret')
main = webview.create_window('Native source integration', origin + '/discover')
api._window = main
outcome = {'error': None}


def close_after_loading(source_id="zlib", selector="z-bookcard", count_expected=2):
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        view = api._views.get(source_id)
        if view and view.window:
            try:
                current = view.window.get_current_url() or ''
                count = view.window.evaluate_js("document.querySelectorAll(" + __import__('json').dumps(selector) + ").length")
                if current.startswith(source_origin) and count >= count_expected:
                    # Reproduce broken WKWebView cookie enumeration. Search
                    # must work regardless, using the retained native context.
                    def no_cookies():
                        raise RuntimeError('Cookie API unavailable')
                    view.window.get_cookies = no_cookies
                    api._on_closing(view)
                    return
            except Exception:
                pass
        time.sleep(.1)
    outcome['error'] = source_id + ' did not navigate to real results'
    api._shutdown()
    main.destroy()


def run():
    try:
        threading.Thread(target=close_after_loading, daemon=True).start()
        result = api.connect_source('zlib', 'plato')
        assert result == {'connected': True}, result
        assert len(source.search('plato')) == 2
        # All subsequent catalogue requests must use the same native view.
        def forbidden(*args, **kwargs):
            raise AssertionError('Provider returned to Requests after connecting')
        source._session.get = forbidden
        import requests
        results = requests.get(origin + '/results', params={'q': 'aristotle'}, timeout=15).json()
        assert len(results) == 2, results
        assert all('aristotle' in book['title'] for book in results), results
        detail = source._request('/book/1')
        assert 'Book details' in detail.text
        for source_id, query, selector, count in (
                ("annas", "annas plato", "body", 3),
                ("welib", "welib plato", ".book-card", 1),
                ("libgen", "libgen plato", "#tablelibgen tr", 3)):
            # Anna's results are deliberately in comments (body is the only
            # visible element); capture must still recognize their presence.
            threading.Thread(target=close_after_loading,
                             args=(source_id, selector, 1), daemon=True).start()
            assert api.connect_source(source_id, query) == {"connected": True}, source_id
            provider = ds.SOURCES[source_id]
            assert len(provider.search(query)) == count, source_id
            assert len(provider.search(query + " new")) == count, source_id
        print('NATIVE_SOURCE_OK: all four native source flows, placeholder fallback, cookie failure, first and subsequent searches, detail lookup', flush=True)
    except BaseException as exc:
        outcome['error'] = repr(exc)
        print('NATIVE_SOURCE_FAILED:', repr(exc), flush=True)
    finally:
        api._shutdown()
        main.destroy()


webview.start(run, gui='qt' if sys.platform.startswith('linux') else None)
loop.add_callback(loop.stop)
container.shutdown()
for instance in (source_server, bad_server):
    instance.shutdown()
if outcome['error']:
    raise SystemExit(outcome['error'])
