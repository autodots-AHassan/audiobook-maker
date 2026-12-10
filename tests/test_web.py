import io
import json
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from http.server import ThreadingHTTPServer

import pytest

import audiobook_maker.web as web
from audiobook_maker import pipeline, web_input
from audiobook_maker.common import say, set_progress_listener, set_say_listener
from audiobook_maker.pipeline import BookAnalysis, ConversionOutcome, FrontSectionSummary

VOICES = [{"id": "en-us", "name": "English"}, {"id": "en-gb", "name": "British"}]
ANALYSIS = BookAnalysis(
    source_type="TXT",
    suggested_title="Suggested Title",
    suggested_author="Suggested Author",
    words_total=1200,
    main_start="Chapter 1",
    main_headings=["Chapter 1", "Chapter 2"],
    front_sections=[
        FrontSectionSummary("Copyright", "likely remove", 20, "Copyright 2026"),
        FrontSectionSummary("Dedication", "likely keep", 6, "For my family"),
    ],
    warnings=[],
    details=[],
    has_cover_art=False,
)


@pytest.fixture
def server(tmp_path, monkeypatch):
    calls = []

    def fake_process_source(source, settings, _authors, _force, paths, options):
        calls.append((settings, options))
        say(f"Converting {source.name} with {settings.voice}")
        book_dir = paths.finished_dir / (options.title or "Book")
        book_dir.mkdir(parents=True)
        (book_dir / "Book.m4b").write_bytes(b"m4b")
        (paths.reports_dir / "Book report.txt").write_text("report", encoding="utf-8")
        return ConversionOutcome.COMPLETED

    monkeypatch.setattr(web, "analyse_source", lambda *_args: ANALYSIS)
    monkeypatch.setattr(web, "process_source", fake_process_source)
    manager = web.JobManager(tmp_path, VOICES, keep_hours=1, max_workers=4)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), web.make_handler(manager, 1024))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}", manager, calls
    httpd.shutdown()
    httpd.server_close()
    set_say_listener(None)
    set_progress_listener(None)


def request(url, data=None, json_body=None, method=None):
    headers = {}
    if json_body is not None:
        data = json.dumps(json_body).encode()
        headers["Content-Type"] = "application/json"
    try:
        with urllib.request.urlopen(urllib.request.Request(url, data=data, headers=headers, method=method)) as r:
            return r.status, r.read(), r.headers
    except urllib.error.HTTPError as error:
        return error.code, error.read(), error.headers


def wait_for(base, job_id, states):
    for _ in range(200):
        job = json.loads(request(f"{base}/api/jobs/{job_id}")[1])
        if job["status"] in states:
            return job
        time.sleep(0.02)
    raise AssertionError(job)


def upload(base):
    status, body, _ = request(base + "/api/books?filename=Book.txt", b"Some text")
    assert status == 201
    return wait_for(base, json.loads(body)["id"], {"ready", "failed"})


def test_page_assets_and_security_headers(server):
    base, _manager, _calls = server
    status, body, headers = request(base + "/")
    assert status == 200 and b"Audiobook Maker" in body
    csp = headers["Content-Security-Policy"]
    assert "script-src 'self'" in csp and "unsafe-inline" not in csp
    assert headers["X-Frame-Options"] == "DENY"
    for name in ("app.js", "app.css", "theme.js"):
        status, body, _ = request(f"{base}/static/{name}")
        assert status == 200 and body
    assert request(base + "/static/../web.py")[0] == 404

    config = json.loads(request(base + "/api/config")[1])
    assert config["voices"] == VOICES and config["max_workers"] == 4


def test_upload_review_convert_and_download(server):
    base, _manager, calls = server
    job = upload(base)
    assert job["status"] == "ready"
    assert job["analysis"]["suggested_title"] == "Suggested Title"
    assert [s["heading"] for s in job["analysis"]["front_sections"]] == ["Copyright", "Dedication"]

    settings = {
        "voice": "en-gb",
        "rate": 240,
        "bitrate": 256,
        "output": "m4b",
        "workers": 2,
        "title": "  My   Book ",
        "author": "Me",
        "front_matter": [1],
    }
    status, body, _ = request(f"{base}/api/jobs/{job['id']}/start", json_body=settings)
    assert status == 202, body
    job = wait_for(base, job["id"], {"done", "failed"})

    assert job["status"] == "done", job
    assert "Converting Book.txt with en-gb" in job["log"]
    chosen_settings, options = calls[0]
    assert (chosen_settings.rate, chosen_settings.bitrate, chosen_settings.output_format) == (
        240,
        256,
        "m4b",
    )
    assert options.title == "My Book" and options.author == "Me"
    assert options.front_matter_keep == (1,) and options.jobs == 2
    assert [f["label"] for f in job["files"]] == [
        "M4B audiobook",
        "All files (ZIP)",
        "Conversion report",
    ]
    status, body, headers = request(base + job["files"][0]["url"])
    assert status == 200 and body == b"m4b"
    assert "attachment" in headers["Content-Disposition"]

    # A finished job cannot be started again.
    status, _, _ = request(f"{base}/api/jobs/{job['id']}/start", json_body=settings)
    assert status == 400


def test_downloads_disable_caching_and_redact_request_logs(server, capsys):
    base, _manager, _calls = server
    job = upload(base)
    assert start(base, job["id"])[0] == 202
    job = wait_for(base, job["id"], {"done"})
    download = next(file for file in job["files"] if file["name"].endswith(".m4b"))
    for method, expected_body in (("GET", b"m4b"), ("HEAD", b"")):
        status, body, headers = request(base + download["url"], method=method)
        assert status == 200 and body == expected_body
        assert headers["Cache-Control"] == "no-store"

    logs = capsys.readouterr().err
    assert "GET /api/jobs/[redacted]/files/[redacted]" in logs
    assert "HEAD /api/jobs/[redacted]/files/[redacted]" in logs
    assert job["id"] not in logs
    assert download["name"] not in logs


@pytest.mark.parametrize(
    "settings, message",
    [
        ({"voice": "nope"}, "listed voices"),
        ({"voice": ["en-us"]}, "listed voices"),
        ({"rate": 5}, "Speech rate"),
        ({"rate": "fast"}, "whole number"),
        ({"rate": 200.5}, "whole number"),
        ({"bitrate": 100}, "Bitrate"),
        ({"output": "wav"}, "Output"),
        ({"output": []}, "Output"),
        ({"workers": 9}, "Workers"),
        ({"front_matter": [5]}, "Front matter"),
        ({"front_matter": "all"}, "Front matter"),
        ({"title": "x" * 201}, "Title"),
    ],
)
def test_rejects_bad_settings(server, settings, message):
    base, _manager, _calls = server
    job = upload(base)
    status, body, _ = request(f"{base}/api/jobs/{job['id']}/start", json_body=settings)
    assert status == 400
    assert message in json.loads(body)["error"]


@pytest.mark.parametrize("settings", [{}, {"workers": None}])
def test_automatic_workers_respect_server_limit(server, settings):
    base, manager, calls = server
    job = upload(base)
    assert start(base, job["id"], **settings)[0] == 202
    wait_for(base, job["id"], {"done"})
    assert calls[0][1].jobs == manager.max_workers


def test_track_failure_preserves_upload_and_error(server, monkeypatch):
    base, manager, _calls = server
    monkeypatch.setattr(web, "analyse_source", web_input.analyse_source)
    monkeypatch.setattr(web, "process_source", web_input.process_source)

    def fail_speech(_voice):
        raise RuntimeError("Speech service unavailable.")

    monkeypatch.setattr(pipeline, "prepare_speech_voice", fail_speech)
    text = b"Chapter 1\n\nThis book has a short first chapter."
    status, body, _ = request(base + "/api/books?filename=Book.txt", text)
    assert status == 201
    job_id = json.loads(body)["id"]
    assert wait_for(base, job_id, {"ready", "failed"})["status"] == "ready"
    assert start(base, job_id)[0] == 202
    job = wait_for(base, job_id, {"failed", "cancelled", "done"})
    assert job["status"] == "failed"
    assert job["error"] == "Speech service unavailable."
    assert manager.get(job_id).source.read_bytes() == text


def test_rejects_bad_uploads_and_unknown_jobs(server):
    base, _manager, _calls = server
    status, body, _ = request(base + "/api/books?filename=book.exe", b"text")
    assert status == 400 and "Unsupported" in json.loads(body)["error"]
    assert request(base + "/api/books?filename=book.txt", b"x" * 2048)[0] == 413
    assert request(base + "/api/jobs/" + "0" * 32)[0] == 404
    assert request(base + "/api/jobs/" + "0" * 32 + "/files/..%2F..%2Fetc%2Fpasswd")[0] == 404


def test_progress_hook_and_expiry(server, tmp_path):
    base, manager, _calls = server
    job = upload(base)
    stored = manager.get(job["id"])
    with manager.lock:
        manager.current = stored
    manager._progress(3, 7)
    with manager.lock:
        manager.current = None
    assert json.loads(request(f"{base}/api/jobs/{job['id']}")[1])["progress"] == {
        "done": 3,
        "total": 7,
    }

    manager.remove_expired(now=time.time() + 7200)
    assert manager.get(job["id"]) is None
    assert not stored.directory.exists()


def test_preview_validates_and_caches(server, monkeypatch):
    base, manager, _calls = server
    made = []

    def fake_audio(_text_file, mp3_file, _temp_dir, settings, _text):
        made.append((settings.voice, settings.rate))
        mp3_file.write_bytes(b"ID3preview")

    monkeypatch.setattr(web, "create_audio_from_text", fake_audio)
    for _ in range(2):
        status, body, headers = request(base + "/api/preview?voice=en-us&rate=200")
        assert status == 200 and body == b"ID3preview"
        assert headers["Content-Type"] == "audio/mpeg"
    assert made == [("en-us", 200)]
    assert request(base + "/api/preview?voice=bad&rate=200")[0] == 400
    assert request(base + "/api/preview?voice=en-us&rate=9999")[0] == 400


def blocking_conversion(monkeypatch):
    """Make conversions run a long command that only cancellation can stop."""
    from audiobook_maker.common import run_cancellable

    def slow_process_source(*_args):
        run_cancellable(["sleep", "30"])
        return ConversionOutcome.COMPLETED

    monkeypatch.setattr(web, "process_source", slow_process_source)


def start(base, job_id, **settings):
    payload = {"voice": "en-us", "rate": 200, "output": "m4b", "bitrate": 128, **settings}
    return request(f"{base}/api/jobs/{job_id}/start", json_body=payload)


def cancel(base, job_id):
    return request(f"{base}/api/jobs/{job_id}/cancel", data=b"")


def test_cancel_before_start_deletes_the_upload(server):
    base, manager, _calls = server
    job = upload(base)
    directory = manager.get(job["id"]).directory
    assert job["can_cancel"] is True

    status, body, _ = cancel(base, job["id"])
    assert status == 200 and json.loads(body)["status"] == "cancelled"
    assert not directory.exists()
    assert cancel(base, job["id"])[0] == 409
    assert start(base, job["id"])[0] == 400


def test_cancel_stops_a_running_conversion_and_frees_the_queue(server, monkeypatch):
    base, manager, _calls = server
    blocking_conversion(monkeypatch)
    manager.max_queue = 1
    job = upload(base)
    assert start(base, job["id"])[0] == 202
    wait_for(base, job["id"], {"running"})

    # The queue is full while the conversion runs.
    status, body, _ = request(base + "/api/books?filename=Other.txt", b"More text")
    assert status == 503 and "busy" in json.loads(body)["error"]

    began = time.monotonic()
    status, body, _ = cancel(base, job["id"])
    assert status == 200 and json.loads(body)["status"] in {"cancelling", "cancelled"}
    job = wait_for(base, job["id"], {"cancelled", "failed", "done"})
    assert job["status"] == "cancelled" and job["error"] is None and job["files"] == []
    assert time.monotonic() - began < 5
    assert not manager.get(job["id"]).directory.exists()
    assert manager.reserved == 0

    status, _, _ = request(base + "/api/books?filename=Other.txt", b"More text")
    assert status == 201


def test_cancel_while_queued_skips_the_conversion(server, monkeypatch):
    base, manager, calls = server
    blocking_conversion(monkeypatch)
    first, second = upload(base), upload(base)
    assert start(base, first["id"])[0] == 202
    wait_for(base, first["id"], {"running"})
    assert start(base, second["id"])[0] == 202
    queued = json.loads(request(f"{base}/api/jobs/{second['id']}")[1])
    assert queued["status"] == "queued" and queued["queue_position"] == 1

    assert json.loads(cancel(base, second["id"])[1])["status"] == "cancelled"
    cancel(base, first["id"])
    wait_for(base, first["id"], {"cancelled"})
    time.sleep(0.1)
    assert manager.get(second["id"]).status == "cancelled"


def test_storage_limit_refuses_uploads_and_large_conversions(server):
    base, manager, _calls = server
    manager.max_storage_bytes = 4
    status, body, _ = request(base + "/api/books?filename=Book.txt", b"Some text")
    assert status == 507 and "out of space" in json.loads(body)["error"]

    manager.max_storage_bytes = 64 * 1024
    job = upload(base)
    # 1,200 words at 200 words per minute is six minutes of audio: megabytes, not kilobytes.
    status, body, _ = start(base, job["id"])
    assert status == 507 and "lower bitrate" in json.loads(body)["error"]
    assert manager.get(job["id"]).status == "ready" and manager.reserved == 0


def test_estimate_output_bytes_counts_every_copy():
    one = web.estimate_output_bytes(1800, 180, 128, "m4b")
    assert one == 10 * 60 * 128 * 1000 // 8 * 3
    assert web.estimate_output_bytes(1800, 180, 128, "both") == one * 2


def test_interrupted_upload_leaves_nothing_behind(server):
    _base, manager, _calls = server
    with pytest.raises(web.RequestError, match="interrupted"):
        manager.upload("Book.txt", io.BytesIO(b"short"), 100)
    assert list(manager.data_dir.iterdir()) == []
    assert manager.reserved == 0 and manager.jobs == {}


def test_concurrent_upload_counts_towards_queue_limit(server):
    base, manager, _calls = server
    manager.max_queue = 1
    uploading = threading.Event()
    resume = threading.Event()

    class PausedUpload(io.BytesIO):
        def read(self, size):
            uploading.set()
            assert resume.wait(5)
            return super().read(size)

    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(manager.upload, "First.txt", PausedUpload(b"book"), 4)
        try:
            assert uploading.wait(5)
            status, body, _ = request(base + "/api/books?filename=Second.txt", b"book")
            assert status == 503 and "busy" in json.loads(body)["error"]
        finally:
            resume.set()
        job = pending.result(timeout=5)
    assert wait_for(base, job.id, {"ready"})["status"] == "ready"
    assert manager.uploading == manager.reserved == 0


def test_unstarted_books_expire_sooner(server):
    base, manager, _calls = server
    manager.keep_seconds = 24 * 3600
    job = upload(base)
    manager.remove_expired(now=time.time() + 1800)
    assert manager.get(job["id"]) is not None
    manager.remove_expired(now=time.time() + 2 * 3600)
    assert manager.get(job["id"]) is None


def test_port_option_and_busy_port_message(capsys, tmp_path, monkeypatch):
    with pytest.raises(SystemExit):
        web.parse_args(["--port", "70000"])
    assert web.parse_args(["--port", "0"]).port == 0

    monkeypatch.setattr(web, "check_tool", lambda _tool: None)
    monkeypatch.setattr(web, "check_speech_engine", lambda: None)
    monkeypatch.setattr(web, "list_voices", lambda: [("en-us", "English")])
    holder = ThreadingHTTPServer(("127.0.0.1", 0), web.make_handler(None, 1))
    try:
        port = holder.server_address[1]
        assert web.main(["--port", str(port), "--data-dir", str(tmp_path)]) == 1
    finally:
        holder.server_close()
        set_say_listener(None)
        set_progress_listener(None)
    assert f"Port {port} is already in use" in capsys.readouterr().err


def test_job_folders_from_an_earlier_run_are_removed(tmp_path):
    old_job = tmp_path / ("a" * 32)
    (old_job / "downloads").mkdir(parents=True)
    keep = tmp_path / "notes"
    keep.mkdir()
    manager = web.JobManager(tmp_path, VOICES, keep_hours=1)
    set_say_listener(None)
    set_progress_listener(None)
    assert manager.removed_on_start == 1
    assert not old_job.exists() and keep.exists()


def test_guide_pages_show_the_repository_docs(server):
    base, _manager, _calls = server
    status, body, headers = request(base + "/guide")
    page = body.decode()
    assert status == 200 and headers["Content-Type"].startswith("text/html")
    assert "<title>Web interface guide · Audiobook Maker</title>" in page
    assert '<h2 id="convert-a-book">Convert a book</h2>' in page
    assert 'href="/guide/app"' in page  # ../../README.md becomes a guide page
    assert "script-src 'self'" in headers["Content-Security-Policy"]

    for slug, heading in [
        ("app", "<h1 id=\"audiobook-maker\">Audiobook Maker</h1>"),
        ("command-line", "Command-line guide"),
        ("migration", "Switch from the Audiobook Maker 1.x installer"),
        ("changelog", "Unreleased"),
    ]:
        status, body, _ = request(f"{base}/guide/{slug}")
        assert status == 200 and heading in body.decode(), slug
    readme = request(base + "/guide/app")[1].decode()
    assert 'href="/guide/command-line"' in readme and 'href="/guide/migration"' in readme
    assert 'href="https://github.com/sitinox/audiobook-maker/blob/main/LICENSE"' in readme
    assert request(base + "/guide/releasing")[0] == 404
    assert request(base + "/guide/../web.py")[0] == 404


def test_guide_markdown_cannot_inject_html():
    from audiobook_maker.guide import render_markdown

    page = render_markdown(
        "# Title\n\n<script>alert(1)</script>\n\n[bad](javascript:alert(1)) [ok](#title)\n",
        "audiobook_maker/docs/web-interface.md",
    )
    assert page.title == "Title"
    assert "<script>" not in page.body and "&lt;script&gt;" in page.body
    assert 'href="javascript' not in page.body
    assert 'href="#title"' in page.body


def raw_request(base, path, method="GET", headers=None, body=None):
    from http.client import HTTPConnection
    from urllib.parse import urlsplit

    url = urlsplit(base)
    connection = HTTPConnection(url.hostname, url.port, timeout=10)
    connection.putrequest(method, path, skip_host=True)
    for name, value in {"Host": url.netloc, **(headers or {})}.items():
        connection.putheader(name, value)
    if body is not None:
        connection.putheader("Content-Length", str(len(body)))
    connection.endheaders(body)
    response = connection.getresponse()
    result = response.status, response.read()
    connection.close()
    return result


@pytest.fixture
def guarded_server(server):
    base, manager, calls = server
    httpd = ThreadingHTTPServer(
        ("127.0.0.1", 0),
        web.make_handler(manager, 1024, web.allowed_host_names("127.0.0.1", [])),
    )
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}", manager, calls
    httpd.shutdown()
    httpd.server_close()


def test_server_on_this_computer_only_answers_to_its_own_names(guarded_server):
    base, _manager, _calls = guarded_server
    port = base.rsplit(":", 1)[1]
    assert raw_request(base, "/api/config")[0] == 200
    for host in (f"localhost:{port}", f"[::1]:{port}"):
        assert raw_request(base, "/api/config", headers={"Host": host})[0] == 200
    status, body = raw_request(base, "/api/config", headers={"Host": f"evil.example:{port}"})
    assert status == 421 and b"does not answer" in body


def test_other_websites_cannot_send_requests(guarded_server):
    base, _manager, _calls = guarded_server
    upload = "/api/books?filename=Book.txt"
    for headers in (
        {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "no-cors"},
        {"Sec-Fetch-Site": "same-site", "Sec-Fetch-Mode": "cors"},
        {"Origin": "https://evil.example"},
        {"Origin": "null"},
    ):
        status, body = raw_request(base, upload, "POST", headers, b"Some text")
        assert status == 403 and b"other websites" in body, headers
    cross_fetch = {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "cors"}
    assert raw_request(base, "/api/config", headers=cross_fetch)[0] == 403

    # The page itself, and a shared link opened from another site, still work.
    netloc = base.split("//")[1]
    own = {"Sec-Fetch-Site": "same-origin", "Sec-Fetch-Mode": "cors", "Origin": base}
    assert raw_request(base, upload, "POST", own, b"Some text")[0] == 201
    assert raw_request(base, upload, "POST", {"Origin": f"http://{netloc}"}, b"Text")[0] == 201
    link = {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate"}
    assert raw_request(base, "/guide", headers=link)[0] == 200


def test_allowed_host_names():
    assert web.allowed_host_names("127.0.0.1", []) == web.LOOPBACK_HOSTS
    assert web.allowed_host_names("0.0.0.0", []) is None
    names = web.allowed_host_names("127.0.0.1", ["Books.Example.com:443"])
    assert "books.example.com" in names and "localhost" in names
    assert web.host_name("[::1]:8000") == "::1" and web.host_name("example.com") == "example.com"


def test_saved_options_apply_after_the_command_line(tmp_path, monkeypatch, capsys):
    from audiobook_maker import settings

    monkeypatch.setattr(settings, "SETTINGS_PATH", tmp_path / "settings.json")
    assert web.main(["--save"]) == 2
    assert web.main(["--port", "9100", "--data-dir", str(tmp_path / "books"), "--save"]) == 0
    assert web.main(["--allowed-host", "books.example.com", "--save"]) == 0
    saved = json.loads((tmp_path / "web-settings.json").read_text(encoding="utf-8"))
    assert saved == {
        "port": 9100,
        "data_dir": str(tmp_path / "books"),
        "allowed_hosts": ["books.example.com"],
    }
    assert "Restart the web server" in capsys.readouterr().out

    options = web.resolve_options(web.parse_args(["--port", "9200"]), web.load_saved_options())
    assert options["port"] == 9200 and options["data_dir"] == tmp_path / "books"
    assert options["host"] == "127.0.0.1" and options["max_queue"] == 10
    assert web.web_settings_path() in settings.settings_files()

    (tmp_path / "web-settings.json").write_text('{"port": "eighty"}', encoding="utf-8")
    assert web.main([]) == 2
    assert "port must be a whole number" in capsys.readouterr().err


def test_default_data_folder_is_kept_between_runs(monkeypatch, tmp_path):
    from audiobook_maker import system

    monkeypatch.setattr(system, "IS_MACOS", False)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    assert system.web_data_dir() == tmp_path / "audiobook-maker" / "web"
    monkeypatch.setattr(system, "IS_MACOS", True)
    assert system.web_data_dir().parts[-3:] == ("Application Support", "Audiobook Maker", "Web")


def test_forget_settings_deletes_saved_web_options(tmp_path, monkeypatch):
    from audiobook_maker import settings

    monkeypatch.setattr(settings, "SETTINGS_PATH", tmp_path / "app" / "settings.json")
    assert web.main(["--port", "9100", "--save"]) == 0
    assert settings.forget_settings() == [tmp_path / "app" / "web-settings.json"]
    assert not (tmp_path / "app").exists()


def restart(manager, tmp_path):
    """A new manager on the same data folder, as after a server restart."""
    restarted = web.JobManager(tmp_path, VOICES, keep_hours=1)
    set_say_listener(manager._log)
    set_progress_listener(manager._progress)
    return restarted


def test_finished_and_ready_books_survive_a_restart(server, tmp_path):
    base, manager, _calls = server
    done = upload(base)
    start(base, done["id"])
    done = wait_for(base, done["id"], {"done"})
    ready = upload(base)
    queued = upload(base)
    with manager.lock:
        manager.jobs[queued["id"]].status = "queued"
    manager._save(manager.jobs[queued["id"]])
    (tmp_path / ("b" * 32)).mkdir()  # no saved state

    restarted = restart(manager, tmp_path)
    assert restarted.removed_on_start == 1
    kept = restarted.get(done["id"])
    assert kept.status == "done" and [f.name for f in kept.files] == [
        f["name"] for f in done["files"]
    ]
    assert restarted.describe(kept)["log"] == done["log"]
    assert restarted.get(ready["id"]).status == "ready"
    assert restarted.get(ready["id"]).analysis["words_total"] == 1200
    lost = restarted.get(queued["id"])
    assert lost.status == "failed" and "restarted" in lost.error
    assert [p.name for p in lost.directory.iterdir()] == ["job.json"]

    # A finished book whose files have gone is reported, not offered.
    for item in (tmp_path / done["id"] / "downloads").iterdir():
        item.unlink()
    assert restart(manager, tmp_path).get(done["id"]).status == "failed"


def test_status_sends_only_new_log_lines(server):
    base, manager, _calls = server
    job = upload(base)
    start(base, job["id"])
    job = wait_for(base, job["id"], {"done"})
    total = len(job["log"])
    assert total and job["log_start"] == 0
    later = json.loads(request(f"{base}/api/jobs/{job['id']}?log_from={total - 1}")[1])
    assert later["log"] == job["log"][-1:] and later["log_start"] == total - 1
    assert json.loads(request(f"{base}/api/jobs/{job['id']}?log_from={total}")[1])["log"] == []
    # Lines dropped from the start of a long log are skipped, not resent.
    entry = manager.get(job["id"])
    with manager.lock:
        entry.log, entry.log_total = ["x", "y"], 10
    assert manager.describe(entry, 3)["log"] == ["x", "y"]
    assert manager.describe(entry, 9)["log"] == ["y"]


def test_previews_stay_out_of_conversion_logs(server, monkeypatch):
    _base, manager, _calls = server

    def fake_audio(_text, mp3, *_args):
        say("Preview message")
        mp3.write_bytes(b"mp3")

    monkeypatch.setattr(web, "create_audio_from_text", fake_audio)
    job = web.Job("c" * 32, "Book.txt", manager.data_dir, None, None)
    manager.current = job
    try:
        assert manager.preview("en-us", 200) == b"mp3"
    finally:
        manager.current = None
    assert job.log == []


def test_bad_requests_get_clear_answers(server, monkeypatch):
    base, manager, _calls = server
    assert web.make_handler(manager, 1).timeout == web.REQUEST_TIMEOUT
    job = upload(base)
    nested = b"[" * 60000
    status, body, _ = request(f"{base}/api/jobs/{job['id']}/start", data=nested)
    assert status == 400 and b"not valid JSON" in body
    for settings in ({"workers": True}, {"front_matter": [True]}):
        assert request(f"{base}/api/jobs/{job['id']}/start", json_body=settings)[0] == 400

    start(base, job["id"])
    job = wait_for(base, job["id"], {"done"})
    for item in (manager.data_dir / job["id"] / "downloads").iterdir():
        item.unlink()
    assert request(base + job["files"][0]["url"])[0] == 404


def test_unknown_guide_pages_are_not_cached():
    from audiobook_maker import guide

    guide._render.cache_clear()
    for number in range(50):
        assert guide.render_page(f"missing-{number}", "1") is None
    assert guide.render_page("", "1") is not None
    assert guide._render.cache_info().currsize == 1


def test_saved_data_folder_is_a_full_path(tmp_path, monkeypatch):
    from audiobook_maker import settings

    monkeypatch.setattr(settings, "SETTINGS_PATH", tmp_path / "settings.json")
    monkeypatch.chdir(tmp_path)
    assert web.main(["--data-dir", "books", "--save"]) == 0
    saved = json.loads((tmp_path / "web-settings.json").read_text(encoding="utf-8"))
    assert saved["data_dir"] == str(tmp_path.resolve() / "books")
