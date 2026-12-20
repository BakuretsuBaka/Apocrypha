# Find books provider audit and fixes

Audited baseline: `4c39d0ab` (Add Z-Library as a Find Books provider).

## Observed failures

| Provider | Live observation | Code findings |
| --- | --- | --- |
| Library Genesis | The final live search for `plato` returned 25 results. Earlier probes encountered nginx placeholder pages, HTTP 403, and timeouts on individual mirrors. | Listings and download probes used different HTTP sessions. Cover images could leave large empty spaces when they failed. The parser required an explicit `tbody`; its tests copied parser logic instead of calling the actual provider search method. |
| Anna's Archive | `/search?q=plato` redirected to a DDoS-Guard check and returned HTTP 403. | Opening the site in an unrelated browser could never populate the app's Requests session. Download resolution guessed `/slow_download/{md5}/0/{index}` paths instead of reading the book's actual links. Commented result cards and metadata nested in spans were missed. |
| Z-Library | The configured `z-library.sk` domain returned HTTP 503. `z-lib.sk` and `1lib.sk` returned HTTP 513 DiamWall browser verification pages; `z-lib.fm` returned HTTP 503. | Only one domain was tried. Challenge detection ignored HTTP 513 and successful HTTP 200 challenge pages. The download HEAD response was never checked with `raise_for_status()`. Cards missing numeric IDs were deduplicated together. |

These observations describe this execution environment at audit time, not universal availability. Different networks and IP addresses can receive different responses.

## Implemented changes

- Share provider sessions across requests, download probes, streaming, and LibGen covers; retain cookies and the browser User-Agent.
- Try the supplied Z-Library domains with bounded request timeouts and remember the working domain. Keep a reachable verification domain available for the native connection window when other domains are down.
- Detect DDoS-Guard, DiamWall, Cloudflare challenge pages, and nginx placeholders before parsing, including challenges returned with HTTP 200.
- Add **Connect source** to the desktop Find books page. A native provider window permits normal verification or sign-in. Closing that window imports only cookies scoped to that provider and the matching search-page HTML into the separate library process. The page then reloads.
- Reuse the matching native search snapshot for up to 120 seconds. This allows the displayed search to succeed even when a verification cookie is tied to the browser's network fingerprint. Different searches use the normal HTTP provider session.
- Keep the native connection endpoint protected by the per-launch secret, disabled outside desktop mode, and limited to the configured provider domains. External provider windows receive no JavaScript API. Cookie reads happen on a worker thread to avoid blocking the GUI thread.
- Follow Anna's Archive slow-download links actually advertised by each book, rather than fabricating server indexes. Do not skip waiting pages or verification requirements.
- Check download HTTP status, preserve provider cookies, and fall back to a streamed GET when a server rejects HEAD with HTTP 405/501. Close probe responses.
- Parse LibGen rows with or without `tbody`, accept uppercase MD5 links, parse Anna's Archive cards in HTML comments and nested metadata, and handle missing Z-Library numeric IDs and relative URLs.
- Show a specific failure reason for each provider while retaining other providers' results. Avoid displaying request URLs and signed tokens in search errors.
- Remove missing or failed cover elements instead of reserving an empty cover rectangle.

## Validation

- Baseline provider suite: **99 passed**, despite the live failures.
- Updated full suite: **139 passed**, including native handoff simulation, IPC authentication, session scoping, mirror fallback, challenge detection, parsing, download status checks, and source-failure isolation.
- LibGen parser tests now call the production `search()` method rather than duplicating it.
- Final live search: **25 LibGen results**; Anna's Archive and Z-Library correctly reported browser verification requirements.
- `git diff --check` passed.

## Remaining verification and limits

The native GUI was simulated in tests; it was not run on macOS, Windows, or Linux with a real webview. Verification/sign-in and authenticated downloads must still be checked in the packaged desktop app. Site downtime and verification requirements cannot be removed by a parser patch. If a browser-bound verification cookie does not work in Requests, a later blocked query requires connecting that source again; the short-lived search snapshot covers the query opened in the source window. Web-server-only installs do not have the native connection flow.

## Follow-up: persistent native browsing

The initial cookie-copy approach did not establish a working persistent connection. Cookie enumeration can fail on a platform, browser verification can be bound to the browser context, and later queries previously returned to Requests. A valid results page could also be misclassified because its protection-script name remained in the document.

Connected source searches and HTML detail lookups now stay in a retained native webview. Closing the connection window hides it, and authenticated local IPC carries subsequent page requests and responses. Failed cookie export no longer prevents search handoff. The desktop Tornado adapter services requests concurrently so a search waiting for its webview does not block the IPC needed to complete it. Native snapshots wait for hydrated result cards, and connection windows rotate past nginx placeholder mirrors. Anna’s Archive records are parsed individually even when one list wrapper contains several books.

Validation: 148 unit tests pass. A real Qt webview test using local fixtures and the actual Tornado adapter verifies mirror fallback, failed cookie export, a first search, a second query through the library HTTP server, and a book-detail lookup. The release workflow also runs this native test on both macOS architectures and Windows. These fixture tests do not establish that an external source is available or that its file-download endpoint accepts a session.

## Connection reliability follow-up (2026-12-20)

- Capture the requested search while the native window is still visible; if sign-in returns to an account page, resume the original search before importing the session.
- Reject stale navigation, detect empty or unavailable pages, account for lazy comment-based cards, and keep the provider window behind the authenticated IPC interface.
- Allow connecting before entering a query, retain browser-verification mirrors in LibGen's candidate list, and refresh provider-scoped cookies after browser navigation for subsequent file requests.
- A failed cookie export does not block the native search flow, and malformed session imports leave the previous working session unchanged.
- The official Anna's Archive homepage currently publishes a shutdown notice and the search endpoint returns HTTP 404. Report that instead of guessing at replacement domains.
- Live catalogue query for Plato returned 25 results each from Gutenberg, Internet Archive, and LibGen, plus one from Standard Ebooks. WeLib and Z-Library returned verification requirements. They need a human-completed session; no live authenticated download is claimed.
- Validation: 166 automated tests, the real Qt webview smoke test covering all four browser-backed providers with synthetic catalogues, and the independent PDF library-import smoke test passed.

**Retirement:** Anna’s Archive was removed from the provider registry, code, and active tests following the shutdown. Earlier observations above are historical.
