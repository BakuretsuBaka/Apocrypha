"""POST a generated edition through discovery into an isolated Calibre library."""
import hashlib
import io
import os
from pathlib import Path
import sqlite3
import sys
import subprocess
import tempfile
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import desktop
from pypdf import PdfWriter
from requests import Response


def run(root):
    os.environ.update(APOCRYPHA_HOME=root, APOCRYPHA_TOKEN="fixture-token")
    folders = desktop.prepare_folders()
    settings = os.path.join(folders["config"], "app.db")
    sys.argv = ["desktop.py", "-p", settings]
    desktop.configure(settings, folders["Library"], 0)
    from cps import create_app, discover_sources as ds
    with patch("cps.updater_thread.start"):
        app = create_app()
    from cps.discover import discover
    from cps.desktop_login import desktop as login
    from cps.web import web
    app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    for bp in (discover, login, web):
        app.register_blueprint(bp)
    client = app.test_client()
    assert client.get("/desktop-login?token=fixture-token").status_code == 302
    output = io.BytesIO()
    writer = PdfWriter()
    writer.add_blank_page(width=100, height=100)
    writer.write(output)
    book = output.getvalue()
    md5 = hashlib.md5(book).hexdigest()
    def response(data, content_type):
        r = Response()
        r.status_code = 200
        r._content = data
        r._content_consumed = True
        r.headers["Content-Type"] = content_type
        return r
    source = ds.SOURCES["annas"]
    detail = ('<a href="/slow_download/%s/0/1">Slow download</a>' % md5).encode()
    links = b'<a href="https://files.test/wait">Download</a><a href="https://files.test/book.epub">Download</a>'
    form = dict(source="annas", id=md5, title="Local import fixture", author="Test Author")
    with patch.object(source, "_request", side_effect=[response(detail,"text/html"),response(links,"text/html")]), \
            patch.object(source, "stream", side_effect=[response(b"<html>Waiting</html>","text/html"),response(book,"application/octet-stream")]):
        result = client.post("/discover/add", data=form, headers={"Accept":"application/json"})
    assert result.status_code == 201, result.data[:500]
    with sqlite3.connect(Path(folders["Library"]) / "metadata.db") as db:
        row = db.execute("SELECT books.path,data.name,data.format FROM books JOIN data ON data.book=books.id WHERE books.id=?",
                         (result.json["book_id"],)).fetchone()
    assert row and row[2] == "PDF", row
    assert (Path(folders["Library"]) / row[0] / (row[1]+".pdf")).read_bytes() == book
    with patch.object(source, "_request", side_effect=[response(detail, "text/html"), response(links, "text/html")]), \
            patch.object(source, "stream", side_effect=[response(book + b"wrong", "application/pdf"),
                                                       response(b"<html>Waiting</html>", "text/html")]):
        result = client.post("/discover/add", data=form, headers={"Accept": "application/json"})
    assert result.status_code == 422 and result.json["error"]
    with sqlite3.connect(Path(folders["Library"]) / "metadata.db") as db:
        assert db.execute("SELECT COUNT(*) FROM books WHERE title=?", (form["title"],)).fetchone()[0] == 1
    print("Verified imported PDF on disk and in Calibre metadata")


if __name__ == "__main__":
    if len(sys.argv) == 2:
        try:
            run(sys.argv[1])
        except BaseException:
            import traceback
            traceback.print_exc()
            os._exit(1)
        sys.stdout.flush()
        os._exit(0)  # Desktop services normally live until the process exits.
    with tempfile.TemporaryDirectory() as root:
        subprocess.run([sys.executable, __file__, root], check=True, timeout=60)
