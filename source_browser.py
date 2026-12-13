"""Connect a provider's native web view to the separate library process.

No JavaScript API is exposed to the external provider. Credentials stay in the
web view; only its scoped cookies and a search-page snapshot go to localhost.
"""

import threading
from urllib.parse import parse_qs, unquote, urlparse

import requests


def matches_search(url, source_id, query):
    parsed = urlparse(url)
    if source_id == "zlib":
        return unquote(parsed.path).rstrip("/") == "/s/" + query
    key = "q" if source_id == "annas" else "req"
    path = "/search" if source_id == "annas" else "/index.php"
    return parsed.path == path and parse_qs(parsed.query).get(key, [""])[0] == query


class SourceBrowser:
    def __init__(self, port, token):
        self._origin = "http://127.0.0.1:{}".format(port)
        self._headers = {"X-Apocrypha-Token": token}
        self._window = None
        self._lock = threading.Lock()

    def connect_source(self, source_id, query):
        # The API is attached only to the local app window. Also reject calls
        # if that window has navigated away from our origin.
        if (self._window is None or urlparse(self._window.get_current_url() or "").netloc
                != urlparse(self._origin).netloc):
            return {"error": "Open Find books before connecting a source."}
        if source_id not in ("annas", "zlib", "libgen"):
            return {"error": "Unknown source."}
        if not self._lock.acquire(blocking=False):
            return {"error": "Finish connecting the other source first."}
        try:
            return self._connect(source_id, str(query)[:200])
        except Exception:
            # Do not echo URLs, cookies, or response bodies into the app.
            return {"error": "Could not connect the source. Finish verification or sign-in, then try again."}
        finally:
            self._lock.release()

    def _connect(self, source_id, query):
        import webview

        endpoint = self._origin + "/desktop-source/" + source_id
        with requests.get(endpoint, params={"q": query}, headers=self._headers, timeout=10) as response:
            response.raise_for_status()
            info = response.json()
        done = threading.Event()
        result = {"error": "The source window closed before its page was ready."}
        window = webview.create_window(
            "Connect source — finish verification or sign-in, then close this window",
            info["url"], width=1000, height=750, text_select=True)

        def capture():
            try:
                current = window.get_current_url() or ""
                parsed = urlparse(current)
                base = "{}://{}".format(parsed.scheme, parsed.netloc)
                if base not in info["mirrors"]:
                    result["error"] = "Return to the source's search page before closing this window."
                    return
                cookies = []
                for jar in window.get_cookies():
                    for morsel in jar.values():
                        cookies.append({"name": morsel.key, "value": morsel.value,
                                        "domain": morsel["domain"], "path": morsel["path"],
                                        "secure": bool(morsel["secure"])})
                document = ""
                if matches_search(current, source_id, info["query"]):
                    document = window.evaluate_js("document.documentElement.outerHTML") or ""
                payload = {"base": base, "cookies": cookies,
                           "user_agent": window.evaluate_js("navigator.userAgent"),
                           "query": info["query"] if document else "", "document": document}
                with requests.post(endpoint, json=payload, headers=self._headers, timeout=15) as response:
                    response.raise_for_status()
                result.clear()
                result["connected"] = True
            except Exception:
                result["error"] = "Could not read the source session. Finish verification or sign-in and try again."
            finally:
                done.set()
                window.events.closing -= on_closing
                window.destroy()

        capturing = threading.Event()

        def on_closing():
            # Closing callbacks run on the GUI thread. Cookie reads must run on
            # a worker so WKWebView/WebView2 can service them on the GUI thread.
            if not capturing.is_set():
                capturing.set()
                threading.Thread(target=capture, daemon=True).start()
            return False

        window.events.closing += on_closing
        window.events.closed += done.set
        if not done.wait(600):
            return {"error": "Connection timed out. Close the source window and try again."}
        return result
