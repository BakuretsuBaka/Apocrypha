# -*- coding: utf-8 -*-
#  This file is part of Apocrypha, a fork of Calibre-Web.
#  Licensed under the GNU General Public License v3 or later.
"""Book sources for the "Find books" page.

The client names a source and a book id; download URLs are always built here,
never taken from the request.
"""

import re
import hashlib
import zipfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from html import unescape as html_unescape
from urllib.parse import quote, urljoin, urlparse, urlencode
from xml.etree import ElementTree

import logging

import requests
from lxml import etree, html

log = logging.getLogger("cps.discover_sources")

HEADERS = {"User-Agent": "Apocrypha/0.2 (desktop book library)"}
TIMEOUT = (10, 30)
MAX_BYTES = 300 * 1024 * 1024
ATOM = "{http://www.w3.org/2005/Atom}"

LIBGEN_MIRRORS = [
    "https://libgen.vg",
    "https://libgen.la",
    "https://libgen.bz",
    "https://libgen.gl",
    "https://libgen.li",
]


def _check_page(response):
    """Some mirrors return HTTP 200 for a challenge or an unconfigured host."""
    sample = response.content[:16384].lower()
    # Protection scripts may remain on a successfully verified catalogue page.
    # Match the interstitial title, not a script name somewhere in its HTML.
    title_match = re.search(rb"<title[^>]*>(.*?)</title>", sample, re.S)
    title = title_match.group(1) if title_match else sample
    if any(marker in title for marker in (
            b"ddos-guard", b"checking your browser", b"verifying your browser",
            b"diamwall", b"just a moment", b"ddos protection by",
            b"verify you are human")):
        raise ValueError("The source requires browser verification. Use Connect source in the desktop app.")
    if b"the end of anna's archive" in sample and b"locked out of our servers" in sample:
        raise ValueError("Anna's Archive has published a shutdown notice; its catalogue is unavailable.")
    if b"welcome to nginx" in title:
        raise ValueError("The mirror is serving an nginx placeholder instead of its catalogue.")
    url = getattr(response, "url", "")
    if isinstance(url, str) and any(part in urlparse(url).path.lower().split("/")
                                   for part in ("login", "signin", "sign-in")):
        raise ValueError("The source requires sign-in. Use Connect source in the desktop app.")
    response.raise_for_status()


def failure_reason(exc):
    """Keep credentials and signed download URLs out of the UI and logs."""
    if isinstance(exc, requests.Timeout):
        return "The source timed out."
    if isinstance(exc, requests.HTTPError) and exc.response is not None:
        return "The source returned HTTP {}.".format(exc.response.status_code)
    if isinstance(exc, requests.RequestException):
        return "Could not connect to the source."
    if isinstance(exc, etree.ParserError):
        return "The source returned an empty or invalid page."
    return str(exc)


class BrowserSource:
    """A provider session, optionally connected to its native desktop browser."""

    def _init_session(self, mirrors):
        self._mirrors = [m.rstrip("/") for m in mirrors]
        self._base = self._mirrors[0]
        self._connect_base = self._base
        self._session = requests.Session()
        self._session.headers.update(HEADERS)
        self._lock = threading.RLock()
        self._browser_search = None
        self._browser_request = None
        self._failed_mirrors = set()

    def _request(self, path, **kwargs):
        # A session's cookie jar and selected mirror must move together.
        timeout = kwargs.pop("timeout", (4, 10))
        with self._lock:
            if self._browser_request is not None:
                response = self._browser_request(self._base + path, params=kwargs.get("params"))
                _check_page(response)
                parsed = urlparse(response.url or self._base)
                origin = "{}://{}".format(parsed.scheme, parsed.netloc)
                if origin in self._mirrors:
                    # Navigation can refresh the site's cookies or move to
                    # another approved mirror; keep file requests in sync.
                    self._base = self._connect_base = origin
                    cookies = getattr(response, "_apocrypha_cookies", None)
                    if isinstance(cookies, list) and cookies:
                        self._session.cookies = self._scoped_cookies(origin, cookies)
                return response
            last_exc = None
            verification_exc = None
            for base in [self._base] + [m for m in self._mirrors if m != self._base]:
                try:
                    resp = self._session.get(base + path, timeout=timeout, **kwargs)
                    _check_page(resp)
                    self._base = base
                    self._connect_base = base
                    self._failed_mirrors.discard(base)
                    return resp
                except (requests.RequestException, ValueError) as exc:
                    log.warning("%s mirror %s: %s", self.name, base, failure_reason(exc))
                    if isinstance(exc, ValueError) and any(word in str(exc).lower() for word in ("verification", "sign-in")):
                        if verification_exc is None:
                            verification_exc = exc
                            self._connect_base = base
                        self._failed_mirrors.discard(base)
                    else:
                        self._failed_mirrors.add(base)
                    last_exc = exc
            raise verification_exc or last_exc

    def _search_page(self, query, path, **kwargs):
        with self._lock:
            snapshot = self._browser_search
            if snapshot and snapshot[0] == query and time.monotonic() - snapshot[1] < 120:
                return html.fromstring(snapshot[2])
        response = self._request(path, **kwargs)
        if self._browser_request is not None:
            return html.fromstring(response.content.decode("utf-8"))
        return html.fromstring(response.content)

    def connect_browser(self, base, cookies, user_agent, query="", document="", browser_request=None):
        """Accept only this provider's cookies, from the authenticated desktop IPC."""
        if base not in self._mirrors:
            raise ValueError("Unknown source domain.")
        if (not isinstance(cookies, list) or not all(isinstance(c, dict) for c in cookies)
                or not all(isinstance(value, str) for value in (user_agent, query, document))):
            raise ValueError("Invalid source session.")
        if document:
            if len(document.encode("utf-8")) > 16 * 1024 * 1024:
                raise ValueError("Source page is too large.")

            class Page:
                content = document.encode("utf-8")

                def raise_for_status(self):
                    pass
            _check_page(Page())
        # Validate a complete replacement before touching the working session.
        imported = self._scoped_cookies(base, cookies)
        with self._lock:
            self._base = base
            self._connect_base = base
            self._failed_mirrors.discard(base)
            self._session.cookies = imported
            if user_agent:
                self._session.headers["User-Agent"] = user_agent
            self._browser_search = (query, time.monotonic(), document) if query and document else None
            self._browser_request = browser_request

    @staticmethod
    def _scoped_cookies(base, cookies):
        host = urlparse(base).hostname
        imported = requests.cookies.RequestsCookieJar()
        for cookie in cookies:
            if not isinstance(cookie, dict):
                raise ValueError("Invalid source session.")
            name, value = cookie.get("name"), cookie.get("value")
            domain, path = cookie.get("domain", ""), cookie.get("path") or "/"
            if not all(isinstance(item, str) for item in (name, value, domain, path)) or not name:
                raise ValueError("Invalid source session.")
            domain = domain.lstrip(".").lower() or host
            if (host != domain and not host.endswith("." + domain)) or "." not in domain:
                continue
            imported.set(name, value, domain=domain, path=path,
                         secure=bool(cookie.get("secure", True)))
        return imported

    def stream(self, url):
        with self._lock:
            resp = self._session.get(url, timeout=TIMEOUT, stream=True)
            try:
                resp.raise_for_status()
            except requests.RequestException:
                resp.close()
                raise
            return resp

    def _download_headers(self, url):
        """Use the provider's cookies and cope with servers that reject HEAD."""
        with self._lock:
            resp = self._session.head(url, timeout=TIMEOUT, allow_redirects=True)
            if resp.status_code in (405, 501):
                resp.close()
                resp = self._session.get(url, timeout=TIMEOUT, stream=True)
            try:
                resp.raise_for_status()
                return resp.url, dict(resp.headers)
            finally:
                resp.close()


def _get(url, timeout=TIMEOUT, **kwargs):
    response = requests.get(url, headers=HEADERS, timeout=timeout, **kwargs)
    response.raise_for_status()
    return response


def public_domain_year():
    """Works published before this year are in the US public domain."""
    return date.today().year - 95


def clean_author(name):
    """'Shelley, Mary, 1797-1851' -> 'Mary Shelley'."""
    name = re.sub(r",?\s*\(?\b\d{3,4}\??\s*-\s*(\d{3,4}\??)?\)?", "", name or "")
    name = name.strip(" ,.;")
    parts = [p.strip() for p in name.split(",")]
    if len(parts) == 2 and all(parts):
        name = "{} {}".format(parts[1], parts[0])
    return name


class Gutenberg:
    name = "Project Gutenberg"
    id_pattern = re.compile(r"^\d{1,7}$")

    def search(self, query):
        feed = ElementTree.fromstring(
            _get("https://www.gutenberg.org/ebooks/search.opds/", params={"query": query}).content)
        results = []
        for entry in feed.findall(ATOM + "entry"):
            match = re.search(r"/ebooks/(\d+)\.opds", entry.findtext(ATOM + "id", ""))
            if not match:
                continue  # navigation entries such as "Authors"
            book_id = match.group(1)
            results.append({
                "id": book_id,
                "title": entry.findtext(ATOM + "title", "").strip(),
                "author": entry.findtext(ATOM + "content", "").strip(),
                "year": "",
                "cover": "https://www.gutenberg.org/cache/epub/{0}/pg{0}.cover.medium.jpg".format(book_id),
                "page": "https://www.gutenberg.org/ebooks/" + book_id,
            })
        return results

    def resolve(self, book_id):
        return "https://www.gutenberg.org/ebooks/{}.epub3.images".format(book_id), "epub"


class StandardEbooks:
    name = "Standard Ebooks"
    id_pattern = re.compile(r"^[a-z0-9-]+(/[a-z0-9-]+){1,3}$")

    def search(self, query):
        page = html.fromstring(_get("https://standardebooks.org/ebooks", params={"query": query}).content)
        results = []
        for item in page.xpath('//li[@typeof="schema:Book"]'):
            path = item.get("about", "")
            if not path.startswith("/ebooks/"):
                continue
            names = [n.text_content().strip() for n in item.xpath('.//*[@property="schema:name"]')]
            if not names:
                continue
            images = item.xpath('.//img/@src')
            results.append({
                "id": path[len("/ebooks/"):],
                "title": names[0],
                "author": ", ".join(names[1:]),
                "year": "",
                "cover": "",
                # Standard Ebooks refuses hotlinked images, so the app fetches them itself.
                "cover_path": images[0] if images else "",
                "page": "https://standardebooks.org" + path,
            })
        return results

    def resolve(self, book_id):
        url = "https://standardebooks.org/ebooks/{}/downloads/{}.epub".format(
            book_id, book_id.replace("/", "_"))
        # The site answers with a "your download has started" page that
        # forwards to the file; follow it the way a browser would.
        page = _get(url).content
        forward = re.search(rb'http-equiv="refresh" content="0; url=(/ebooks/[^"]+)"', page)
        if forward:
            url = "https://standardebooks.org" + forward.group(1).decode("ascii")
        return url, "epub"


class InternetArchive:
    name = "Internet Archive"
    id_pattern = re.compile(r"^[A-Za-z0-9._-]{1,120}$")

    @staticmethod
    def _open_filter():
        return ("mediatype:texts AND -access-restricted-item:true AND "
                "(format:EPUB OR format:\"Text PDF\") AND "
                "(date:[1000-01-01 TO {}-12-31] OR licenseurl:(*creativecommons* OR *publicdomain*))"
                .format(public_domain_year() - 1))

    def search(self, query):
        words = " ".join(re.findall(r"\w+", query))
        if not words:
            return []
        data = _get("https://archive.org/advancedsearch.php", params={
            "q": "({}) AND {}".format(words.lower(), self._open_filter()),
            "fl[]": ["identifier", "title", "creator", "year"],
            "sort[]": "downloads desc",
            "rows": 25,
            "output": "json",
        }).json()
        results = []
        for doc in data.get("response", {}).get("docs", []):
            creator = doc.get("creator", "")
            if isinstance(creator, list):
                creator = creator[0] if creator else ""
            title = doc.get("title", "")
            if isinstance(title, list):
                title = title[0] if title else ""
            book_id = doc["identifier"]
            results.append({
                "id": book_id,
                "title": title or book_id,
                "author": clean_author(creator),
                "year": str(doc.get("year", "")),
                "cover": "https://archive.org/services/img/" + quote(book_id),
                "page": "https://archive.org/details/" + quote(book_id),
            })
        return results

    def resolve(self, book_id):
        item = _get("https://archive.org/metadata/" + quote(book_id)).json()
        metadata = item.get("metadata", {})
        if str(metadata.get("access-restricted-item", "")).lower() == "true":
            raise ValueError("This item is lending-only and can't be downloaded.")
        licence = str(metadata.get("licenseurl", ""))
        year = re.match(r"\d{4}", str(metadata.get("date", "") or metadata.get("year", "")))
        is_old = year is not None and int(year.group()) < public_domain_year()
        if not (is_old or "creativecommons" in licence or "publicdomain" in licence):
            raise ValueError("This item isn't marked as public domain or openly licensed.")
        files = [f for f in item.get("files", []) if str(f.get("private", "")).lower() != "true"]
        for suffix, extension in ((".epub", "epub"), (".pdf", "pdf")):
            matches = sorted((f["name"] for f in files if f["name"].lower().endswith(suffix)),
                             key=lambda n: (n.lower().endswith("_text.pdf"), len(n)))
            if matches:
                return ("https://archive.org/download/{}/{}".format(quote(book_id), quote(matches[0])),
                        extension)
        raise ValueError("No downloadable EPUB or PDF in this item.")


class LibraryGenesis(BrowserSource):
    name = "Library Genesis"
    id_pattern = re.compile(r"^[0-9a-f]{32}$")

    def __init__(self, mirrors=None):
        self._init_session(mirrors or LIBGEN_MIRRORS)

    def _get_mirror(self, path, timeout=TIMEOUT, **kwargs):
        """Use one cookie session for listings, covers, and file resolution."""
        return self._request(path, timeout=timeout, **kwargs)

    @staticmethod
    def search_params(words):
        return {
            "req": words,
            "columns[]": ["t", "a", "i"],
            "objects[]": ["f", "e", "s", "a", "p", "w"],
            "topics[]": "l",
            "res": 25,
            "covers": "on",
            "gmode": "on",
            "filesuns": "all",
        }

    def connection_urls(self, words):
        path = "/index.php?" + urlencode(self.search_params(words), doseq=True) if words else "/"
        bases = [self._connect_base] + [m for m in self._mirrors if m != self._connect_base]

        def probe(base):
            try:
                response = requests.get(base + path, headers=HEADERS, timeout=(3, 5))
                _check_page(response)
                page = html.fromstring(response.content)
                if page.xpath('//table[@id="tablelibgen"] | //form[.//*[@name="req"]]'):
                    return 0, base + path
            except ValueError as exc:
                if any(word in str(exc).lower() for word in ("verification", "sign-in")):
                    return 1, base + path
            except (requests.RequestException, etree.ParserError):
                pass
            return 2, base + path

        with ThreadPoolExecutor(max_workers=len(bases)) as pool:
            candidates = list(pool.map(probe, bases))
        # A browser challenge is a valid connection candidate, not a dead
        # mirror. If HTTP probes all fail, the native browser can still try.
        reachable = [(priority, url) for priority, url in candidates if priority < 2]
        return [url for _, url in sorted(reachable or candidates, key=lambda x: x[0])]

    def search(self, query):
        words = " ".join(re.findall(r"\w+", query))
        if not words:
            return []
        page = self._search_page(words, "/index.php", params=self.search_params(words))
        table = page.xpath('//table[@id="tablelibgen"]')
        if not table:
            return []
        results = []
        seen = set()
        for row in table[0].xpath(".//tr[td]"):
            cells = row.xpath('td')
            if len(cells) < 10:
                continue
            md5 = self._extract_md5(cells[9])
            if not md5 or md5 in seen:
                continue
            seen.add(md5)
            cover_src = (cells[0].xpath('.//img/@data-src | .//img/@src') or [""])[0]
            cover_path = ""
            if cover_src:
                full = urljoin(self._base + "/", cover_src)
                cover_path = "libgen:" + urlparse(full).path.lstrip("/")
            title = self._extract_title(cells[1])
            author = self._clean_authors(cells[2].text_content().strip())
            publisher = cells[3].text_content().strip()
            year = cells[4].text_content().strip()
            language = cells[5].text_content().strip()
            size = cells[7].text_content().strip()
            extension = cells[8].text_content().strip().lower()
            isbn = self._extract_isbn(cells[1])
            edition_id = (cells[0].xpath('.//a/@href') or [""])[0]
            edition_id = re.search(r"id=(\d+)", edition_id)
            detail = ""
            if edition_id:
                detail = self._base + "/edition.php?id=" + edition_id.group(1)
            results.append({
                "id": md5,
                "title": title or "Untitled",
                "author": author,
                "year": re.match(r"\d{4}", year).group() if re.match(r"\d{4}", year) else "",
                "cover": "",
                "cover_path": cover_path,
                "page": detail or self._base + "/ads.php?md5=" + md5,
                "extension": extension,
                "size": size,
                "publisher": publisher,
                "language": language,
                "isbn": isbn,
            })
        return results

    @staticmethod
    def _extract_md5(mirror_cell):
        for href in mirror_cell.xpath('.//a/@href'):
            match = re.search(r"md5=([0-9a-f]{32})", href, re.I)
            if match:
                return match.group(1).lower()
        return None

    @staticmethod
    def _extract_title(title_cell):
        links = title_cell.xpath('.//a[starts-with(@href, "edition.php")]')
        if links:
            text = links[0].text_content().strip()
            text = re.sub(r"\s+", " ", text)
            isbn_part = title_cell.xpath('.//font[@color="green"]')
            if isbn_part:
                isbn_text = isbn_part[0].text_content().strip()
                if text.endswith(isbn_text):
                    text = text[:-len(isbn_text)].strip()
            return html_unescape(text)
        return title_cell.text_content().strip()[:200]

    @staticmethod
    def _extract_isbn(title_cell):
        isbn_el = title_cell.xpath('.//font[@color="green"]')
        if isbn_el:
            raw = isbn_el[0].text_content().strip()
            isbns = [s.strip() for s in raw.split(";") if re.match(r"^[\d-]{10,17}$", s.strip())]
            return "; ".join(isbns)
        return ""

    @staticmethod
    def _clean_authors(raw):
        parts = [a.strip() for a in raw.split(";") if a.strip()]
        cleaned = []
        for part in parts:
            cleaned.append(clean_author(part))
        return "; ".join(cleaned) if cleaned else ""

    def resolve(self, book_id):
        log.info("Resolving LibGen MD5: %s", book_id)
        ads_page = html.fromstring(
            self._get_mirror("/ads.php", params={"md5": book_id}).content)
        get_links = ads_page.xpath('//a[contains(@href, "get.php")]/@href')
        if not get_links:
            log.warning("No get.php link found on ads page for %s", book_id)
            raise ValueError("Library Genesis did not offer a download link.")
        get_url = urljoin(self._base + "/", get_links[0])
        log.info("Following Library Genesis download link")
        final_url, headers = self._download_headers(get_url)
        content_type = headers.get("Content-Type", "").lower()
        if "text/html" in content_type:
            raise ValueError("Library Genesis returned an error page instead of a file.")
        extension = self._extension_from_headers(headers)
        return final_url, extension

    @staticmethod
    def _extension_from_headers(headers):
        disp = headers.get("Content-Disposition", "")
        fname_match = re.search(r'filename[^;=\n]*=(["\']?)(.+?)\1(?:;|$)', disp)
        if fname_match:
            ext_match = re.search(r'\.(\w{2,5})$', fname_match.group(2).strip())
            if ext_match:
                return ext_match.group(1).lower()
        ct = headers.get("Content-Type", "")
        if "epub" in ct:
            return "epub"
        if "pdf" in ct:
            return "pdf"
        if "djvu" in ct:
            return "djvu"
        return "pdf"


ANNAS_ARCHIVE_BASE = "https://annas-archive.gl"


class AnnasArchive(BrowserSource):
    name = "Anna's Archive"
    id_pattern = re.compile(r"^[0-9a-f]{32}$")

    def __init__(self, base_url=None):
        self._init_session([base_url or ANNAS_ARCHIVE_BASE])

    def search(self, query):
        words = " ".join(re.findall(r"\w+", query))
        if not words:
            return []
        try:
            page = self._search_page(words, "/search", params={"q": words})
        except requests.HTTPError as exc:
            if exc.response is not None and exc.response.status_code == 404:
                # The official site may replace the catalogue with a notice.
                # Check that notice; do not silently swap to unofficial domains.
                try:
                    self._request("/")
                except ValueError:
                    raise
                except requests.RequestException:
                    pass
            raise
        # The site puts some result cards in HTML comments for lazy loading.
        for comment in page.xpath("//comment()"):
            if re.search(r"/md5/[0-9a-f]{32}", comment.text or ""):
                for fragment in html.fragments_fromstring(comment.text):
                    if not isinstance(fragment, str):
                        comment.addprevious(fragment)
        results = []
        seen = set()
        # A list-outer wrapper can contain the entire result list, not one
        # record. Anchor each row at its title and stop before another MD5.
        for title_link in page.xpath('//a[contains(@class, "js-vim-focus") and contains(@href, "/md5/")]'):
            md5_match = re.search(r"/md5/([0-9a-f]{32})", title_link.get("href", ""))
            if not md5_match:
                continue
            md5 = md5_match.group(1)
            if md5 in seen:
                continue
            seen.add(md5)
            item = title_link
            for ancestor in title_link.iterancestors():
                if ancestor.tag in ("body", "html"):
                    break
                ids = {match.group(1) for href in ancestor.xpath('.//a/@href')
                       for match in [re.search(r"/md5/([0-9a-f]{32})", href)] if match}
                if len(ids) > 1:
                    break
                item = ancestor

            cover = (item.xpath('.//img/@data-src | .//img/@src') or [""])[0]
            cover = urljoin(self._base + "/", cover) if cover else ""
            title = title_link.text_content().strip()

            author = ""
            publisher = ""
            for a in item.xpath('.//a[starts-with(@href, "/search?q=")]'):
                inner = html.tostring(a, encoding="unicode")
                if "user-edit" in inner and not author:
                    author = a.text_content().strip()
                elif "company" in inner and not publisher:
                    publisher = a.text_content().strip()

            meta_divs = item.xpath(
                './/div[contains(@class, "text-gray-800") '
                'and contains(@class, "text-sm")]'
            )
            meta_text = meta_divs[0].text_content() if meta_divs else ""
            language, extension, size, year = self._parse_meta(meta_text)

            results.append({
                "id": md5,
                "title": html_unescape(title) or "Untitled",
                "author": html_unescape(author),
                "year": year,
                "cover": cover,
                "page": self._base + "/md5/" + md5,
                "extension": extension,
                "size": size,
                "language": language,
                "publisher": publisher,
            })
        return results

    @staticmethod
    def _parse_meta(text):
        """Parse '✅ English [en] · PDF · 1.7MB · 2000 · ...'."""
        language = ""
        extension = ""
        size = ""
        year = ""
        for part in (p.strip() for p in (text or "").split("·")):
            if not part:
                continue
            lang_match = re.search(
                r"(?:✅\s*)?([A-Za-z][A-Za-z ()-]*)\s*\[(\w+)\]", part
            )
            if lang_match and not language:
                language = lang_match.group(1).strip()
                continue
            if re.match(r"^[A-Z]{2,5}$", part):
                extension = part.lower()
                continue
            if re.match(r"^[\d.]+\s*[KMG]?B$", part, re.I):
                size = part
                continue
            if re.match(r"^\d{4}$", part):
                year = part
                continue
        return language, extension, size, year

    def resolve(self, book_id):
        return next(self.download_links(book_id))

    def download_links(self, book_id):
        log.info("Resolving Anna's Archive MD5: %s", book_id)
        detail = html.fromstring(self._request("/md5/" + book_id).content)
        # Server indexes and path components vary by record. Follow the links
        # advertised for this record rather than inventing slow_download URLs.
        paths = []
        for href in detail.xpath("//a/@href"):
            parsed = urlparse(urljoin(self._base, href))
            if (parsed.netloc == urlparse(self._base).netloc
                    and parsed.path.startswith("/slow_download/" + book_id + "/")):
                path = parsed.path + ("?" + parsed.query if parsed.query else "")
                if path not in paths:
                    paths.append(path)
        if not paths:
            raise ValueError("Anna's Archive did not provide a download link for this book.")
        last_exc = None
        offered = set()
        for path in paths:
            try:
                resp = self._request(path)
                page = html.fromstring(resp.content)
                for anchor in page.xpath("//a[@href]"):
                    href = anchor.get("href")
                    if (
                        urlparse(href).scheme in ("http", "https")
                        and urlparse(href).netloc != urlparse(self._base).netloc
                        and (book_id in href or "download" in anchor.text_content().lower())
                        and "annas-archive" not in (urlparse(href).hostname or "")
                    ):
                        ext = self._extension_from_url(href)
                        if href not in offered:
                            offered.add(href)
                            yield href, ext
            except (requests.RequestException, ValueError) as exc:
                log.info("Anna's Archive download server failed: %s", failure_reason(exc))
                last_exc = exc
                continue
        if offered:
            return
        if last_exc:
            raise last_exc
        raise ValueError(
            "Anna's Archive did not provide a download link for this book."
        )

    @staticmethod
    def _extension_from_url(url):
        path = urlparse(url).path
        ext_match = re.search(r"\.(\w{2,5})$", path)
        if ext_match:
            ext = ext_match.group(1).lower()
            if ext in ("pdf", "epub", "djvu", "mobi", "azw3", "fb2",
                        "txt", "cbr", "cbz"):
                return ext
        return "pdf"


ZLIB_BASE = "https://z-library.sk"


class ZLibrary(BrowserSource):
    name = "Z-Library"
    id_pattern = re.compile(r"^[A-Za-z0-9]+\.[a-z0-9]+$")

    def __init__(self, base_url=None):
        self._init_session([base_url] if base_url else [
            ZLIB_BASE, "https://z-lib.sk", "https://1lib.sk", "https://z-lib.fm",
        ])

    def search(self, query):
        words = " ".join(re.findall(r"\w+", query))
        if not words:
            return []
        page = self._search_page(words, "/s/" + quote(words, safe=""))
        results = []
        seen = set()
        for card in page.xpath("//z-bookcard"):
            dl_path = card.get("download") or ""
            dl_slug = urlparse(dl_path).path.rstrip("/").split("/")[-1] if "/" in dl_path else ""
            if not dl_slug:
                continue
            zlib_id = card.get("id") or dl_slug
            if zlib_id in seen:
                continue
            seen.add(zlib_id)

            extension = (card.get("extension") or "pdf").lower()
            book_id = "{}.{}".format(dl_slug, extension)
            if not self.id_pattern.fullmatch(book_id):
                continue

            cover_src = ""
            img = card.xpath(".//img/@data-src | .//img/@src")
            if img and img[0] and "cover-not-exists" not in img[0]:
                cover_src = urljoin(self._base + "/", img[0])

            title = ""
            title_el = card.xpath('.//*[@slot="title"]')
            if title_el:
                title = title_el[0].text_content().strip()

            author = ""
            author_el = card.xpath('.//*[@slot="author"]')
            if author_el:
                author = author_el[0].text_content().strip()

            href = card.get("href") or ""
            page_url = urljoin(self._base + "/", href) if href else ""

            results.append({
                "id": book_id,
                "title": html_unescape(title) or "Untitled",
                "author": html_unescape(author),
                "year": card.get("year") or "",
                "cover": cover_src,
                "page": page_url,
                "extension": extension,
                "size": card.get("filesize") or "",
                "publisher": card.get("publisher") or "",
                "language": (card.get("language") or "").capitalize(),
            })
        return results

    def resolve(self, book_id):
        slug, extension = book_id.rsplit(".", 1)
        url = self._base + "/dl/" + slug
        log.info("Z-Library download: %s (.%s)", url, extension)
        final_url, headers = self._download_headers(url)
        if "/login" in final_url:
            raise ValueError(
                "Z-Library requires a free account to download books."
            )
        ct = headers.get("Content-Type", "").lower()
        if "text/html" in ct:
            raise ValueError(
                "Z-Library requires a free account to download books."
            )
        return final_url, extension

WELIB_BASE = "https://welib.gl"


class WeLib(BrowserSource):
    name = "WeLib"
    id_pattern = re.compile(r"^[0-9a-f]{32}\.(?:pdf|epub|djvu|mobi|azw3|fb2|txt|cbr|cbz|docx|rtf|zip|unknown)$")

    def __init__(self, base_url=None):
        self._init_session([base_url or WELIB_BASE])

    def search(self, query):
        query = query.strip()
        if not query:
            return []
        page = self._search_page(query, "/search", params={"q": query})
        results = []
        seen = set()
        for card in page.xpath('//*[contains(concat(" ", normalize-space(@class), " "), " book-card ")]'):
            title_links = card.xpath('.//a[h2 and starts-with(@href, "/md5/")]')
            if not title_links:
                continue
            link = title_links[0]
            match = re.fullmatch(r"/md5/([0-9a-fA-F]{32})", urlparse(link.get("href", "")).path)
            if not match:
                continue
            md5 = match.group(1).lower()
            title = link.xpath("./h2")[0].text_content().strip()
            if not title or md5 in seen:
                continue
            seen.add(md5)
            authors = card.xpath('.//p[i[contains(@class, "user-edit")]]/a')
            author = " ".join(a.text_content().strip() for a in authors)
            images = card.xpath('.//img[@data-title]')
            cover = urljoin(self._base + "/", images[0].get("src", "")) if images and images[0].get("src") else ""
            if urlparse(cover).scheme not in ("http", "https"):
                cover = ""
            extension = ""
            size = ""
            year = ""
            language = ""
            formats = card.xpath('.//*[@data-md5 and @data-ext]/@data-ext')
            metadata = card.xpath('.//div[contains(@class, "whitespace-nowrap")]/span[contains(@class, "uppercase")]')
            if metadata:
                for part in metadata[0].getparent().xpath("./span"):
                    value = part.text_content().strip().lstrip("·").strip()
                    if re.fullmatch(r"\d{4}", value):
                        year = value
                    elif re.fullmatch(r"[\d.]+\s*[KMGT]?B", value, re.I):
                        size = value
                    elif part == metadata[0]:
                        if not formats:
                            formats = [value.split("·")[0]]
                    elif not language:
                        language = value
            if formats:
                candidate = formats[0].strip().lower()
                if self.id_pattern.fullmatch(md5 + "." + candidate):
                    extension = candidate
            results.append({
                "id": md5 + "." + (extension or "unknown"),
                "title": title,
                "author": author,
                "cover": cover,
                "page": self._base + "/md5/" + md5,
                "extension": extension,
                "size": size,
                "year": year,
                "language": language,
            })
        return results

    def resolve(self, book_id):
        if not self.id_pattern.fullmatch(book_id):
            raise ValueError("Unknown book.")
        md5, extension = book_id.rsplit(".", 1)
        detail = html.fromstring(self._request("/md5/" + md5).content)
        # Only follow a download link advertised by the selected book's page.
        # Do not fabricate server indices or bypass verification.
        for href in detail.xpath("//a/@href"):
            url = urljoin(self._base + "/", href)
            parsed = urlparse(url)
            if (parsed.scheme == "https" and parsed.netloc == urlparse(self._base).netloc
                    and re.fullmatch(r"/auto_download/" + md5 + r"/\d+/\d+", parsed.path)):
                return url, extension if extension != "unknown" else "pdf"
        raise ValueError("WeLib did not provide a direct download link. Open the book listing to check availability.")


SOURCES = {
    "standardebooks": StandardEbooks(),
    "gutenberg": Gutenberg(),
    "archive": InternetArchive(),
    "libgen": LibraryGenesis(),
    "annas": AnnasArchive(),
    "zlib": ZLibrary(),
    "welib": WeLib(),
}


def standard_ebooks_cover(path):
    """Fetch one Standard Ebooks cover; return (bytes, mime type)."""
    if not re.match(r"^/images/covers/[A-Za-z0-9_@/-]+\.jpg$", path or ""):
        raise ValueError("Unknown cover.")
    response = _get("https://standardebooks.org" + path)
    return response.content, "image/jpeg"


def fetch_cover(path):
    """Fetch a cover image by its cover_path; return (bytes, mime type)."""
    if not path:
        raise ValueError("No cover path.")
    if path.startswith("libgen:"):
        relative = path[len("libgen:"):]
        if not re.match(r"^[A-Za-z0-9_./-]+$", relative) or ".." in relative:
            raise ValueError("Unknown cover.")
        libgen = SOURCES.get("libgen")
        log.info("Fetching cover: /%s", relative)
        # Images must not navigate the retained catalogue webview. A separate
        # request also prevents a grid of covers from occupying the browser's
        # per-source navigation lock while a search is waiting for native IPC.
        response = requests.get(libgen._base + "/" + relative,
                                headers=dict(libgen._session.headers),
                                cookies=libgen._session.cookies.copy(), timeout=(3, 5))
        response.raise_for_status()
        ct = response.headers.get("Content-Type", "")
        if not ct.startswith("image/"):
            log.info("Cover response is not an image: %s", ct)
            raise ValueError("Not an image.")
        return response.content, ct
    return standard_ebooks_cover(path)


def search(query, source_ids=None, errors=None):
    """Return ([result, ...], [name of each source that failed])."""
    chosen = [(k, v) for k, v in SOURCES.items() if not source_ids or k in source_ids]

    def run(entry):
        key, source = entry
        try:
            found = source.search(query)
        except (requests.RequestException, ElementTree.ParseError, etree.ParserError, ValueError) as exc:
            reason = failure_reason(exc)
            log.warning("Search failed for %s: %s", source.name, reason)
            if errors is not None:
                errors[key] = reason
            return [], source.name
        except Exception:
            # A parser bug in one source must not 500 the page and hide the others' results.
            log.exception("Search crashed for %s", source.name)
            if errors is not None:
                errors[key] = "This source returned something unexpected."
            return [], source.name
        for book in found:
            book.update(source=key, source_name=source.name)
        return found, None

    if not chosen:
        return [], []
    with ThreadPoolExecutor(max_workers=len(chosen)) as pool:
        outcomes = list(pool.map(run, chosen))
    return ([book for found, _ in outcomes for book in found],
            [failed for _, failed in outcomes if failed])


MAGIC_BYTES = {
    "epub": b"PK",
    "pdf": b"%PDF",
    "djvu": b"AT&T",
    "mobi": b"BOOK",
}


def download(source_id, book_id, target):
    """Download a book into the open binary file `target`; return its extension."""
    source = SOURCES.get(source_id)
    if source is None or not source.id_pattern.fullmatch(book_id or "") or ".." in book_id:
        raise ValueError("Unknown book.")
    log.info("Downloading %s/%s", source_id, book_id)
    if isinstance(source, AnnasArchive):
        candidates = source.download_links(book_id)
    else:
        candidates = [source.resolve(book_id)]
    last_error = None
    for url, extension in candidates:
        target.seek(0)
        target.truncate()
        try:
            return _receive_book(source, book_id, url, extension, target)
        except (ValueError, requests.RequestException) as exc:
            last_error = exc
    raise last_error or ValueError("The source offered no downloadable file.")


def _receive_book(source, book_id, url, extension, target):
    stream_fn = getattr(source, "stream", None)
    ctx = stream_fn(url) if stream_fn else _get(url, stream=True)
    checksum = hashlib.md5() if isinstance(source, AnnasArchive) else None
    with ctx as response:
        content_type = response.headers.get("Content-Type", "").lower()
        if "text/html" in content_type or "application/xhtml" in content_type:
            raise ValueError("The source returned a web page. Open the book listing to check download availability.")
        for chunk in response.iter_content(64 * 1024):
            if target.tell() + len(chunk) > MAX_BYTES:
                raise ValueError("The file is too large.")
            if checksum is not None:
                checksum.update(chunk)
            target.write(chunk)
    if not target.tell():
        raise ValueError("The source returned an empty file.")
    target.flush()
    target.seek(0)
    prefix = target.read(1024)
    if prefix.lstrip(b"\xef\xbb\xbf \t\r\n").lower().startswith((b"<!doctype html", b"<html", b"<head", b"<body")):
        raise ValueError("The source returned a web page. Open the book listing to check download availability.")
    if checksum is not None and checksum.hexdigest() != book_id:
        raise ValueError("The downloaded file does not match the selected edition.")
    # Signed links can omit the real suffix or end in a script name.
    if b"%PDF-" in prefix[:1024]:
        return "pdf"
    if prefix.startswith(b"AT&TFORM"):
        return "djvu"
    if prefix[60:68] in (b"BOOKMOBI", b"TEXtREAd"):
        return "azw3" if extension == "azw3" else "mobi"
    if prefix.startswith(b"PK"):
        try:
            with zipfile.ZipFile(target) as archive:
                if "META-INF/container.xml" in archive.namelist():
                    return "epub"
        except zipfile.BadZipFile:
            raise ValueError("The source returned an incomplete archive.")
    if extension in MAGIC_BYTES:
        raise ValueError("{} did not return a valid {} file.".format(source.name, extension.upper()))
    return extension
