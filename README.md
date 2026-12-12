# Apocrypha

A desktop book library and e-reader for macOS, built on [Calibre-Web](https://github.com/janeczku/calibre-web).

## Features

- **Library** with covers, authors, series, tags, shelves and ratings, stored in the Calibre format.
- **Metadata editing**, with lookup from Open Library, Google Books and others.
- **Find books**: search Standard Ebooks, Project Gutenberg and Internet Archive, and add a book in one click.
  Only public-domain and openly licensed books are offered.
- **Upload** the files you already have.
- **Built-in reader** for EPUB, PDF, TXT and comics.
- **Send to Kindle** by email.
- **Updates**: the app offers new releases at start and under the Updates menu.

## Install

Download the zip for your Mac from [Releases](https://github.com/BakuretsuBaka/Apocrypha/releases)
(`x86_64` for Intel, `arm64` for Apple Silicon), unzip it and move `Apocrypha.app` to Applications.
The app is not notarized, so the first launch needs right-click, then **Open**
(on newer macOS: **System Settings, Privacy & Security, Open Anyway**).

Your library and settings live in `~/Library/Application Support/Apocrypha`.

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

Pushing a `vX.Y.Z` tag builds both Mac apps and publishes a release.

On Intel Macs `cryptography` is held at 48.x, the last series that ships a build for them.

## License

GPL-3.0, as Calibre-Web. See [LICENSE](LICENSE). Calibre-Web is the work of its authors; Apocrypha is a fork of it.
