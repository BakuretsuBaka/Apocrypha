import hashlib
import io

import pytest

import app_update
from cps import discover_sources as sources


def release(tag, digest="sha256:abc", url=None):
    name = app_update.asset_name()
    return {"tag_name": tag, "assets": [{
        "name": name, "digest": digest,
        "browser_download_url": url or app_update.DOWNLOAD_PREFIX + tag + "/" + name}]}


def test_update_only_when_newer_and_verifiable():
    assert app_update.find_update(release("v0.2.0"), "0.1.0")["version"] == "0.2.0"
    assert app_update.find_update(release("v0.1.0"), "0.1.0") is None
    assert app_update.find_update(release("v0.2.0", digest=None), "0.1.0") is None
    assert app_update.find_update(release("v0.2.0", url="https://example.com/x.zip"), "0.1.0") is None


@pytest.mark.parametrize("files,safe", [
    (["Apocrypha", "Apocrypha.exe", "_internal"], False),
    (["_internal"], True),
    (["_internal", "holiday.jpg"], False),
])
def test_update_never_swaps_a_shared_folder(monkeypatch, tmp_path, files, safe):
    for name in files + [app_update.executable_name()] if safe else files:
        (tmp_path / name).touch()
    monkeypatch.setattr(app_update.sys, "frozen", True, raising=False)
    monkeypatch.setattr(app_update.sys, "platform", "linux")
    monkeypatch.setattr(app_update.sys, "executable", str(tmp_path / app_update.executable_name()))
    assert (app_update.installed_app() is not None) == safe


def test_install_reports_progress(monkeypatch, tmp_path):
    data = b"x" * 1000

    class Response:
        headers = {"Content-Length": str(len(data))}
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def raise_for_status(self): pass
        def iter_content(self, size): return (data[i:i + 250] for i in range(0, len(data), 250))

    app = tmp_path / "Apocrypha"
    app.mkdir()
    monkeypatch.setattr(app_update, "installed_app", lambda: str(app))
    monkeypatch.setattr(app_update.requests, "get", lambda *a, **k: Response())
    monkeypatch.setattr(app_update, "unpack", lambda archive, work: str(tmp_path))
    monkeypatch.setattr(app_update, "swap", lambda new, old: None)
    steps = []
    app_update.install({"url": "u", "sha256": hashlib.sha256(data).hexdigest()},
                       lambda message, percent=None: steps.append((message, percent)))
    assert steps == [("Downloading", 0), ("Downloading", 25), ("Downloading", 50), ("Downloading", 75),
                     ("Downloading", 100), ("Installing", None), ("Restarting", None)]


def test_author_cleanup():
    assert sources.clean_author("Shelley, Mary, 1797-1851") == "Mary Shelley"
    assert sources.clean_author("Plato") == "Plato"


@pytest.mark.parametrize("source,book_id", [
    ("elsewhere", "1"), ("gutenberg", "../1"), ("archive", ".."),
    ("standardebooks", "https://example.com/book"),
])
def test_download_rejects_unknown_ids(source, book_id):
    with pytest.raises(ValueError):
        sources.download(source, book_id, io.BytesIO())


def test_cover_fetch_is_limited_to_cover_images():
    with pytest.raises(ValueError):
        sources.standard_ebooks_cover("/../secret")
