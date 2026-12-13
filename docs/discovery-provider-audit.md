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
