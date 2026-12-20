"""Keep verified source pages in their native browser for subsequent requests.

External sites receive no Python/JavaScript bridge. Only the local library
process can ask the native process to navigate an approved source window.
"""

import json
import logging
import threading
import time
from urllib.parse import parse_qs, unquote, urlparse

import requests

log = logging.getLogger(__name__)


def matches_search(url, source_id, query):
    parsed = urlparse(url)
    if source_id == "zlib":
        return unquote(parsed.path).rstrip("/") == "/s/" + query
    key = "q" if source_id in ("annas", "welib") else "req"
    path = "/search" if source_id in ("annas", "welib") else "/index.php"
    return parsed.path.rstrip("/") == path and parse_qs(parsed.query).get(key, [""])[0] == query


# Strip large scripts and styles, preserving result comments and custom cards.
# This also avoids sending a site's inline scripts through the local IPC API.
READ_PAGE = r"""(function() {
  var root = document.documentElement.cloneNode(true);
  root.querySelectorAll('script,style,link,meta:not([charset])').forEach(function(n) { n.remove(); });
  // Anna’s Archive has used HTML comments for lazy result rows.
  var walker = document.createTreeWalker(document.documentElement, 128);
  var commented = 0;
  while (walker.nextNode()) {
    if (/\/md5\/[0-9a-f]{32}/i.test(walker.currentNode.nodeValue || '')) commented++;
  }
  return {url: location.href, title: document.title, ready: document.readyState,
          document: root.outerHTML, user_agent: navigator.userAgent,
          count: document.querySelectorAll('z-bookcard,a[href*="/md5/"],#tablelibgen tr,.book-card').length + commented};
})()"""


def page_problem(snapshot):
    title = (snapshot.get("title") or "").lower()
    document = (snapshot.get("document") or "").lower()
    if "the end of anna's archive" in document and "locked out of our servers" in document:
        return "shutdown"
    if any(word in title for word in ("welcome to nginx", "404 not found", "502 bad gateway",
                                     "503 service unavailable", "this site can’t be reached",
                                     "this site can't be reached", "problem loading page")):
        return "placeholder"
    if any(word in title for word in ("ddos-guard", "diamwall", "checking your browser",
                                      "verifying your browser", "just a moment", "verify you are human")):
        return "verification"
    if any(part in urlparse(snapshot.get("url", "")).path.lower().split("/")
           for part in ("login", "signin", "sign-in")):
        return "login"
    return None


class _View:
    def __init__(self, source_id, info):
        self.source_id = source_id
        self.info = info
        self.window = None
        self.lock = threading.Lock()
        self.connecting = True
        self.capturing = False
        self.done = threading.Event()
        self.result = {}
        self.mirror_index = 0
        self.on_closing = None
        self.cookie_export_disabled = False


class SourceBrowser:
    def __init__(self, port, token):
        self._origin = "http://127.0.0.1:{}".format(port)
        self._headers = {"X-Apocrypha-Token": token}
        self._window = None
        self._lock = threading.Lock()
        self._views = {}
        self._stop = threading.Event()
        self._started = False
        # Local IPC must never pass through an OS HTTP proxy.
        self._ipc = requests.Session()
        self._ipc.trust_env = False

    def _start(self):
        if not self._started:
            self._started = True
            threading.Thread(target=self._poll, daemon=True).start()

    def _shutdown(self):
        self._stop.set()
        for view in list(self._views.values()):
            try:
                view.result = {"error": "The app was closed."}
                view.done.set()
                view.window.events.closing -= view.on_closing
                view.window.destroy()
            except Exception:
                pass

    def _post(self, path, payload):
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        with self._ipc.post(self._origin + path, data=data,
                            headers=dict(self._headers, **{"Content-Type": "application/json"}),
                            timeout=20) as response:
            if response.status_code >= 400:
                try:
                    reason = response.json().get("error", "")
                except ValueError:
                    reason = ""
                # Only app-generated messages, never arbitrary server bodies.
                if reason in ("The mirror is serving an nginx placeholder instead of its catalogue.",
                              "The source requires browser verification. Use Connect source in the desktop app.",
                              "Source page is too large.", "Invalid source session.",
                              "Unknown source domain."):
                    raise ValueError(reason)
            response.raise_for_status()

    def _poll(self):
        while not self._stop.is_set():
            try:
                with self._ipc.get(self._origin + "/desktop-source/jobs", headers=self._headers,
                                   timeout=5) as response:
                    response.raise_for_status()
                    jobs = response.json().get("jobs", [])
                for job in jobs:
                    threading.Thread(target=self._execute, args=(job,), daemon=True).start()
            except requests.RequestException:
                pass
            self._stop.wait(.4)

    @staticmethod
    def _same_origin(url, origin):
        parsed = urlparse(url)
        return "{}://{}".format(parsed.scheme, parsed.netloc) == origin

    def _approved(self, view, url):
        return any(self._same_origin(url, origin) for origin in view.info["mirrors"])

    def _snapshot(self, view, timeout=15, expected_url=None):
        deadline = time.monotonic() + timeout
        previous = None
        while not self._stop.is_set() and time.monotonic() < deadline:
            try:
                snapshot = view.window.evaluate_js(READ_PAGE)
            except Exception:
                # The document can be replaced while the native JS call is in flight.
                self._stop.wait(.3)
                continue
            if isinstance(snapshot, dict) and snapshot.get("ready") == "complete":
                actual_url = snapshot.get("url", "")
                problem = page_problem(snapshot)
                if expected_url and not problem and not self._same_navigation(expected_url, actual_url):
                    self._stop.wait(.3)
                    continue
                path = urlparse(actual_url).path
                is_search = path.startswith("/s/") or path in ("/search", "/index.php")
                document = snapshot.get("document", "").lower()
                has_empty_result = any(text in document for text in (
                    "no results", "nothing found", "no books found", "no matches found",
                    "0 results", "0 books found", "no search results", "no items found"))
                # Hidden webviews throttle JS timers. readyState=complete can
                # precede hydrated cards by a second or more.
                if is_search and not snapshot.get("count") and not has_empty_result and not problem:
                    self._stop.wait(.3)
                    continue
                signature = (snapshot.get("url"), snapshot.get("count"), len(snapshot.get("document", "")))
                if signature == previous:
                    return snapshot
                previous = signature
            self._stop.wait(.3)
        raise ValueError("The source page has not finished loading. Open the source and try again.")

    @staticmethod
    def _same_navigation(expected, actual):
        a, b = urlparse(expected), urlparse(actual)
        if unquote(a.path).rstrip("/") != unquote(b.path).rstrip("/"):
            return False
        # Sites can append tracking or verification parameters, but must not
        # return an old search or a different book.
        expected_params = parse_qs(a.query, keep_blank_values=True)
        actual_params = parse_qs(b.query, keep_blank_values=True)
        # LibGen may normalize or omit default filters. Identity parameters
        # (query, edition, hash) must still match.
        identity = {key: value for key, value in expected_params.items() if key in ("q", "req", "md5", "id")}
        return all(actual_params.get(key) == value for key, value in (identity or expected_params).items())

    def _navigate(self, view, url):
        view.window.load_url(url)
        if not view.window.events.loaded.wait(25):
            raise ValueError("The source page timed out. Reconnect this source.")
        return self._snapshot(view, expected_url=url)

    def _execute(self, job):
        result = {"error": "Reconnect this source before searching."}
        view = self._views.get(job.get("source"))
        try:
            if view is not None and not view.connecting and self._approved(view, job["url"]):
                with view.lock:
                    if view.connecting:
                        raise ValueError("Finish connecting this source before searching.")
                    snapshot = self._navigate(view, job["url"])
                    if not self._approved(view, snapshot["url"]):
                        raise ValueError("The source redirected outside its configured domains. Reconnect it.")
                    problem = page_problem(snapshot)
                    if problem:
                        if problem == "shutdown":
                            raise ValueError("Anna's Archive has published a shutdown notice; its catalogue is unavailable.")
                        if problem == "placeholder":
                            raise ValueError("The source is unavailable. Reconnect to try a working mirror.")
                        # Reopen through Connect source so the refreshed session is
                        # actually exported; an unsolicited view would just hide on close.
                        raise ValueError("The source requires verification or sign-in again. Use Connect source.")
                    result = {"url": snapshot["url"], "document": snapshot["document"],
                              "cookies": self._cookies(view)}
        except ValueError as exc:
            result = {"error": str(exc)}
        except Exception as exc:
            log.warning("Source browser request failed (%s)", type(exc).__name__)
            result = {"error": "The source window failed to load the page. Reconnect this source."}
        try:
            self._post("/desktop-source/jobs", {"id": job["id"], "result": result})
        except requests.RequestException:
            pass

    def connect_source(self, source_id, query):
        current = urlparse(self._window.get_current_url() or "") if self._window else urlparse("")
        if ("{}://{}".format(current.scheme, current.netloc) != self._origin
                or current.path.rstrip("/") != "/discover"):
            return {"error": "Open Find books before connecting a source."}
        if source_id not in ("annas", "zlib", "libgen", "welib"):
            return {"error": "Unknown source."}
        if not self._lock.acquire(blocking=False):
            return {"error": "Finish connecting the other source first."}
        try:
            self._start()
            return self._connect(source_id, str(query)[:200])
        except Exception as exc:
            log.warning("Source connection failed (%s)", type(exc).__name__)
            return {"error": "Could not open the source. Please try again."}
        finally:
            self._lock.release()

    def _connect(self, source_id, query):
        import webview

        path = "/desktop-source/" + source_id
        with self._ipc.get(self._origin + path, params={"q": query}, headers=self._headers, timeout=25) as response:
            if response.status_code == 503 and source_id == "libgen":
                return {"error": "No LibGen mirror returned a catalogue. Try again later."}
            response.raise_for_status()
            info = response.json()
        view = self._views.get(source_id)
        if view is None:
            view = _View(source_id, info)
            self._views[source_id] = view
            view.window = webview.create_window(
                "Connect source — finish verification or sign-in, then close this window",
                html="<html><title>Connecting</title></html>", width=1000, height=750, text_select=True)
            view.on_closing = lambda: self._on_closing(view)
            view.window.events.closing += view.on_closing
            view.window.events.loaded += lambda: self._skip_placeholder(view)
            view.window.load_url(info["url"])
        else:
            view.info = info
            view.connecting = True
            view.capturing = False
            view.done.clear()
            view.result = {}
            view.mirror_index = 0
            with view.lock:
                view.window.show()
                view.window.load_url(info["url"])
        if not view.done.wait(600):
            view.connecting = False
            view.window.hide()
            return {"error": "Connection timed out. Reopen Connect source and try again."}
        return view.result

    def _skip_placeholder(self, view):
        if not view.connecting or view.capturing:
            return
        try:
            snapshot = view.window.evaluate_js(READ_PAGE)
            if isinstance(snapshot, dict) and page_problem(snapshot) == "placeholder":
                candidates = view.info.get("candidates", [view.info["url"]])
                view.mirror_index += 1
                if view.mirror_index < len(candidates):
                    view.window.load_url(candidates[view.mirror_index])
                else:
                    view.window.hide()
                    view.result = {"error": "No working mirror was found. Try again later."}
                    view.connecting = False
                    view.done.set()
        except Exception as exc:
            log.warning("Source mirror check failed (%s)", type(exc).__name__)

    def _on_closing(self, view):
        # Never destroy the verified webview. Hiding it retains cookies, browser
        # identity, and JS state for the next search and book-page lookup.
        if view.connecting and not view.capturing:
            view.capturing = True
            threading.Thread(target=self._capture, args=(view,), daemon=True).start()
        elif not view.connecting:
            threading.Thread(target=view.window.hide, daemon=True).start()
        return False

    def _cookies(self, view):
        if view.cookie_export_disabled:
            return []
        done = threading.Event()
        result = []

        def read():
            try:
                for jar in view.window.get_cookies():
                    for morsel in jar.values():
                        result.append({"name": morsel.key, "value": morsel.value,
                                       "domain": morsel["domain"], "path": morsel["path"],
                                       "secure": bool(morsel["secure"])})
            except Exception as exc:
                log.warning("Source cookie export unavailable (%s)", type(exc).__name__)
            finally:
                done.set()

        threading.Thread(target=read, daemon=True).start()
        if not done.wait(2):
            # A native cookie callback can fail without waking its caller.
            # Never let optional export block the verified-browser handoff.
            view.cookie_export_disabled = True
            log.warning("Source cookie export timed out; retaining browser context")
            return []
        return result

    def _capture(self, view):
        try:
            # Capture before hiding: WKWebView and Qt throttle suspended views,
            # and search results may still be hydrating.
            with view.lock:
                snapshot = self._snapshot(view)
                if not self._approved(view, snapshot["url"]):
                    raise ValueError("Return to the source's search page before closing this window.")
                problem = page_problem(snapshot)
                if problem == "shutdown":
                    raise ValueError("Anna's Archive has published a shutdown notice; its catalogue is unavailable.")
                if problem == "placeholder":
                    raise ValueError("No working mirror was found. The source is unavailable.")
                if problem:
                    raise ValueError("Finish verification or sign-in before closing the source window.")
                query = view.info["query"]
                if query and not matches_search(snapshot["url"], view.source_id, query):
                    # Normal sign-in can return the user to the account/home
                    # page. Load the originally requested search in the same
                    # verified browser, never treat a landing page as results.
                    current_base = "{}://{}".format(urlparse(snapshot["url"]).scheme,
                                                   urlparse(snapshot["url"]).netloc)
                    target = next((candidate for candidate in view.info.get("candidates", [view.info["url"]])
                                   if self._same_origin(candidate, current_base)), view.info["url"])
                    snapshot = self._navigate(view, target)
                    if not self._approved(view, snapshot["url"]) or page_problem(snapshot):
                        raise ValueError("Finish verification or sign-in before closing the source window.")
                    if not matches_search(snapshot["url"], view.source_id, query):
                        raise ValueError("Return to the requested search page before closing this window.")
                cookies = self._cookies(view)
                parsed = urlparse(snapshot["url"])
                payload = {"base": "{}://{}".format(parsed.scheme, parsed.netloc),
                           "cookies": cookies, "user_agent": snapshot.get("user_agent", ""),
                           "query": query if matches_search(snapshot["url"], view.source_id, query) else "",
                           "document": snapshot["document"], "browser_transport": True}
            self._post("/desktop-source/" + view.source_id, payload)
            view.result = {"connected": True}
            view.connecting = False
        except ValueError as exc:
            view.result = {"error": str(exc)}
        except Exception as exc:
            log.warning("Source handoff failed (%s)", type(exc).__name__)
            view.result = {"error": "Could not transfer the source page. Please reconnect the source."}
        finally:
            view.connecting = False
            try:
                view.window.hide()
            except Exception:
                pass
            view.capturing = False
            view.done.set()
