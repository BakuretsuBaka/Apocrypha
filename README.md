[![Buy Me a Coffee](https://img.shields.io/badge/Buy%20Me%20a%20Coffee-bakubaka-FFDD00?logo=buymeacoffee&logoColor=black)](https://buymeacoffee.com/bakubaka)

# Apocrypha

A desktop book library and e-reader for macOS, Windows and Linux, built on [Calibre-Web](https://github.com/janeczku/calibre-web).

## Features

- **Library** with covers, authors, series, tags, shelves and ratings, stored in the Calibre format.
- **Metadata editing**, with lookup from Open Library, Google Books and others.
- **Find books**: search Standard Ebooks, Project Gutenberg, Internet Archive, Library Genesis, Anna’s Archive, Z-Library and WeLib.
  Add available books to the library; use Connect source when a provider requires verification or sign-in.
- **Upload** the files you already have.
- **Built-in reader** for EPUB, PDF, TXT and comics.
- **Send to Kindle** by email.
- **Updates**: the app offers new releases at start and under the Updates menu.

## Install

Download the file for your computer from [Releases](https://github.com/BakuretsuBaka/Apocrypha/releases).

- **macOS:** `macos-x86_64` for Intel, `macos-arm64` for Apple Silicon. Unzip and move `Apocrypha.app`
  to Applications. It is not notarized, so the first launch needs right-click, then **Open**
  (on newer macOS: **System Settings, Privacy & Security, Open Anyway**).
- **Windows:** unzip `windows-x86_64` and run `Apocrypha\Apocrypha.exe`. It is not signed, so
  SmartScreen may ask: **More info, Run anyway**. It needs the WebView2 runtime, which Windows 11 includes.
- **Linux:** unpack `linux-x86_64` and run `Apocrypha/Apocrypha`.

Keep the `Apocrypha` folder as it is: the updater only replaces a folder that holds nothing else.

Your library and settings live in `~/Library/Application Support/Apocrypha` (macOS),
`%APPDATA%\\Apocrypha` (Windows) or `~/.local/share/Apocrypha` (Linux).

## Send to Kindle

1. **Admin, Edit Email Server Settings**: enter your mail provider's SMTP details.
2. Click your name (**admin**) and enter your Kindle's email address.
3. In Amazon's settings, add your sending address to the approved senders.

A **Send to eReader** button then appears on each book.

## Develop

```sh
python3.12 -m venv .venv
.venv/bin/pip install --only-binary cryptography,lxml -r requirements.txt pywebview pyinstaller pytest
.venv/bin/python desktop.py                      # run
.venv/bin/python -m pytest tests                 # test
.venv/bin/pyinstaller --noconfirm Apocrypha.spec # build dist/Apocrypha.app
```

Pushing a `vX.Y.Z` tag builds all four apps, launches each one and publishes a release.
On Linux, also `pip install "pywebview[qt]"` to run from source.

On Intel Macs `cryptography` is held at 48.x, the last series that ships a build for them.

## License

GPL-3.0, as Calibre-Web. See [LICENSE](LICENSE). Calibre-Web is the work of its authors; Apocrypha is a fork of it.
