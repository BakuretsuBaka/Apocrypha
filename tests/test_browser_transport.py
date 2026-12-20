import threading
import time

import pytest

from browser_transport import BrowserTransport


def test_native_job_round_trip_preserves_query_and_utf8_document():
    broker = BrowserTransport()
    result = {}
    def request():
        result['response'] = broker.request('welib', 'https://welib.test/search', params={'q': 'Über den Menschen'})
    thread = threading.Thread(target=request)
    thread.start()
    deadline = time.monotonic() + 2
    jobs = []
    while not jobs and time.monotonic() < deadline:
        jobs = broker.take()
    assert len(jobs) == 1
    assert 'q=%C3%9Cber+den+Menschen' in jobs[0]['url']
    assert broker.complete(jobs[0]['id'], {'url': jobs[0]['url'], 'document': '<title>Über den Menschen</title>'})
    thread.join(2)
    assert not thread.is_alive()
    assert 'Über den Menschen' in result['response'].text
    assert not broker.complete(jobs[0]['id'], {})


def test_timed_out_jobs_are_not_dispatched_later():
    broker = BrowserTransport()
    with pytest.raises(ValueError, match='did not respond'):
        broker.request('zlib', 'https://zlib.test/s/plato', timeout=.001)
    assert broker.take() == []
