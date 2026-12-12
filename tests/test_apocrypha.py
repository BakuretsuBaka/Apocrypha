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
