"""The browser session endpoint must remain private to the native process."""

import pytest
from flask import Flask

from cps import csrf, discover_sources as ds
from cps.desktop_login import desktop


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv('APOCRYPHA_TOKEN', 'launch-secret')
    monkeypatch.setenv('APOCRYPHA_DESKTOP', '1')
    source = ds.ZLibrary(base_url='https://zlib.test')
    monkeypatch.setitem(ds.SOURCES, 'zlib', source)
    app = Flask(__name__)
    app.config.update(SECRET_KEY='test', TESTING=True, WTF_CSRF_ENABLED=True)
    csrf.init_app(app)
    app.register_blueprint(desktop)
    with app.test_client() as client:
        yield client, source


def test_source_ipc_requires_launch_secret_even_with_csrf_exemption(client):
    browser, _ = client
    assert browser.get('/desktop-source/zlib').status_code == 403
    assert browser.post('/desktop-source/zlib', json={}).status_code == 403
    assert browser.get('/desktop-source/zlib', headers={'X-Apocrypha-Token': 'wrong'}).status_code == 403


def test_source_ipc_disabled_outside_desktop(client, monkeypatch):
    browser, _ = client
    monkeypatch.delenv('APOCRYPHA_DESKTOP')
    assert browser.get('/desktop-source/zlib', headers={'X-Apocrypha-Token': 'launch-secret'}).status_code == 403


def test_native_ipc_returns_fixed_source_url_and_imports_session(client):
    browser, source = client
    headers = {'X-Apocrypha-Token': 'launch-secret'}
    info = browser.get('/desktop-source/zlib?q=plato', headers=headers)
    assert info.json['url'] == 'https://zlib.test/s/plato'
    result = browser.post('/desktop-source/zlib', headers=headers, json={
        'base': 'https://zlib.test', 'cookies': [{'name': 'session', 'value': 'secret', 'domain': 'zlib.test'}],
        'user_agent': 'NativeBrowser',
    })
    assert result.status_code == 200
    assert source._session.cookies.get('session') == 'secret'


def test_native_ipc_refuses_other_domains_and_unknown_sources(client):
    browser, _ = client
    headers = {'X-Apocrypha-Token': 'launch-secret'}
    assert browser.post('/desktop-source/zlib', headers=headers, json={'base': 'https://other.test'}).status_code == 400
    assert browser.get('/desktop-source/unknown', headers=headers).status_code == 404


def test_jobs_endpoint_requires_launch_secret(client):
    browser, _ = client
    assert browser.get('/desktop-source/jobs').status_code == 403
    assert browser.post('/desktop-source/jobs', json={}).status_code == 403


def test_native_connection_enables_browser_transport(client):
    browser, source = client
    result = browser.post('/desktop-source/zlib', headers={'X-Apocrypha-Token': 'launch-secret'},
                          json={'base': 'https://zlib.test', 'browser_transport': True})
    assert result.status_code == 200
    assert callable(source._browser_request)
