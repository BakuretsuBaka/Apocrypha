"""Private, in-memory requests from the library process to native source views."""

import queue
import secrets
import threading
from urllib.parse import urlencode, urlsplit, urlunsplit

import requests


class BrowserTransport:
    def __init__(self):
        self._queue = queue.Queue()
        self._pending = {}
        self._lock = threading.Lock()

    def request(self, source_id, url, params=None, timeout=50):
        if params:
            parts = urlsplit(url)
            query = parts.query + ("&" if parts.query else "") + urlencode(params, doseq=True)
            url = urlunsplit(parts._replace(query=query))
        job = {"id": secrets.token_hex(16), "source": source_id, "url": url}
        state = {"event": threading.Event(), "result": None}
        with self._lock:
            self._pending[job["id"]] = state
        self._queue.put(job)
        try:
            if not state["event"].wait(timeout):
                raise ValueError("The source window did not respond. Reconnect this source.")
            result = state["result"]
            if result.get("error"):
                raise ValueError(result["error"])
            response = requests.Response()
            response.status_code = 200
            response.url = result.get("url") or url
            response._content = result.get("document", "").encode("utf-8")
            response.encoding = "utf-8"
            response._apocrypha_cookies = result.get("cookies", [])
            return response
        finally:
            with self._lock:
                self._pending.pop(job["id"], None)

    def take(self):
        jobs = []
        while len(jobs) < 3:
            try:
                job = self._queue.get_nowait()
            except queue.Empty:
                break
            with self._lock:
                if job["id"] in self._pending:
                    jobs.append(job)
        return jobs

    def complete(self, job_id, result):
        with self._lock:
            state = self._pending.get(job_id)
            if state is None or state["event"].is_set():
                return False
            state["result"] = result
            state["event"].set()
            return True


broker = BrowserTransport()
