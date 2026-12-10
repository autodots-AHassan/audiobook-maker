import json
import threading
import time
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

import audiobook_maker.web as web
from audiobook_maker.common import say, set_say_listener
from audiobook_maker.pipeline import ConversionOutcome

VOICES = [{"id": "en-us", "name": "English"}]


@pytest.fixture
def server(tmp_path, monkeypatch):
    def fake_process_source(source, settings, _authors, _force, paths, options):
        say(f"Converting {source.name} with {settings.voice}")
        book_dir = paths.finished_dir / (options.title or "Book")
        book_dir.mkdir(parents=True)
        (book_dir / "Book.m4b").write_bytes(b"m4b")
        (paths.reports_dir / "Book report.txt").write_text("report", encoding="utf-8")
        return ConversionOutcome.COMPLETED

    monkeypatch.setattr(web, "process_source", fake_process_source)
    manager = web.JobManager(tmp_path, VOICES, keep_hours=1)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), web.make_handler(manager, 1024))
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()
    httpd.server_close()
    set_say_listener(None)


def request(url, data=None):
    try:
        with urllib.request.urlopen(urllib.request.Request(url, data=data)) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()


def test_index_and_config(server):
    status, body = request(server + "/")
    assert status == 200 and b"Audiobook Maker" in body
    status, body = request(server + "/api/config")
    assert status == 200 and json.loads(body)["voices"] == VOICES


def test_upload_convert_and_download(server):
    status, body = request(
        server + "/api/jobs?filename=Book.txt&voice=en-us&title=My%20Book", b"Some text"
    )
    assert status == 201
    job_id = json.loads(body)["id"]

    for _ in range(100):
        job = json.loads(request(f"{server}/api/jobs/{job_id}")[1])
        if job["status"] in {"done", "failed"}:
            break
        time.sleep(0.05)

    assert job["status"] == "done", job
    assert "Converting Book.txt with en-us" in job["log"]
    names = [item["name"] for item in job["files"]]
    assert names == ["Book.m4b", "My Book.zip", "Book report.txt"]
    status, body = request(server + job["files"][0]["url"])
    assert status == 200 and body == b"m4b"


@pytest.mark.parametrize(
    "query, message",
    [
        ("filename=book.exe", "Unsupported file type"),
        ("filename=book.txt&voice=nope", "listed voices"),
        ("filename=book.txt&rate=5", "Speech rate"),
        ("filename=book.txt&bitrate=100", "Bitrate"),
        ("filename=book.txt&output=wav", "Output"),
    ],
)
def test_rejects_bad_uploads(server, query, message):
    status, body = request(f"{server}/api/jobs?{query}", b"text")
    assert status == 400
    assert message in json.loads(body)["error"]


def test_rejects_large_upload_and_unknown_files(server):
    status, _ = request(server + "/api/jobs?filename=book.txt", b"x" * 2048)
    assert status == 413
    status, _ = request(server + "/api/jobs/" + "0" * 32)
    assert status == 404
    status, _ = request(server + "/api/jobs/" + "0" * 32 + "/files/..%2F..%2Fetc%2Fpasswd")
    assert status == 404
