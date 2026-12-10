"""Browser front end for Audiobook Maker.

Run ``audiobook-web`` and open the printed address. Visitors upload a book,
pick a voice and output format, watch progress, and download the result.
Conversions run one at a time in a background worker; each job has its own
private project folder and an unguessable id.
"""

import argparse
import json
import queue
import re
import shutil
import tempfile
import threading
import time
import uuid
import zipfile
from dataclasses import dataclass, field
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Optional
from urllib.parse import parse_qs, quote, unquote, urlparse

from .audio import get_espeak_voices, speech_engine
from .common import (
    DEFAULT_BITRATE,
    DEFAULT_RATE,
    DEFAULT_VOICE,
    MAX_SPEECH_RATE,
    MIN_SPEECH_RATE,
    SUPPORTED_EXTENSIONS,
    VERSION,
    ConversionOptions,
    ProjectPaths,
    Settings,
    check_tool,
    set_say_listener,
)
from .pipeline import ConversionOutcome, process_source
from .settings import get_installed_voices

BITRATES = (128, 192, 256, 320)
OUTPUT_FORMATS = ("mp3", "m4b", "both")
JOB_ID_PATTERN = re.compile(r"^[0-9a-f]{32}$")
MAX_LOG_LINES = 2000


@dataclass
class Job:
    id: str
    filename: str
    settings: Settings
    options: ConversionOptions
    directory: Path
    status: str = "queued"
    error: Optional[str] = None
    log: list[str] = field(default_factory=list)
    files: list[str] = field(default_factory=list)
    created: float = field(default_factory=time.time)
    finished: Optional[float] = None


class JobManager:
    def __init__(self, data_dir: Path, voices: list[dict], keep_hours: float) -> None:
        self.data_dir = data_dir
        self.voices = voices
        self.voice_ids = {voice["id"] for voice in voices}
        self.keep_seconds = keep_hours * 3600
        self.jobs: dict[str, Job] = {}
        self.pending: "queue.Queue[str]" = queue.Queue()
        self.lock = threading.Lock()
        self.current: Optional[Job] = None
        set_say_listener(self._log)
        threading.Thread(target=self._work, name="audiobook-web-worker", daemon=True).start()
        threading.Thread(target=self._clean, name="audiobook-web-cleaner", daemon=True).start()

    # ----- logging -------------------------------------------------------

    def _log(self, message: str) -> None:
        with self.lock:
            job = self.current
            if job is None:
                print(message, flush=True)
                return
            job.log.extend(message.splitlines() or [""])
            if len(job.log) > MAX_LOG_LINES:
                del job.log[: len(job.log) - MAX_LOG_LINES]

    # ----- job lifecycle -------------------------------------------------

    def submit(self, filename: str, data: bytes, params: dict[str, str]) -> Job:
        name = Path(filename.replace("\\", "/")).name.strip()
        if not name or name.startswith("."):
            raise ValueError("The uploaded file needs a name.")
        if Path(name).suffix.lower() not in SUPPORTED_EXTENSIONS:
            raise ValueError("Unsupported file type. Upload a PDF, TXT, DOCX, or EPUB book.")
        if Path(name).suffix.lower() == ".pdf" and shutil.which("pdftotext") is None:
            raise ValueError("PDF conversion is not available on this server.")
        if not data:
            raise ValueError("The uploaded file is empty.")

        voice = params.get("voice") or self.voices[0]["id"]
        if voice not in self.voice_ids:
            raise ValueError("Choose one of the listed voices.")
        try:
            rate = int(params.get("rate") or DEFAULT_RATE)
            bitrate = int(params.get("bitrate") or DEFAULT_BITRATE)
        except ValueError as error:
            raise ValueError("Speech rate and bitrate must be whole numbers.") from error
        if not MIN_SPEECH_RATE <= rate <= MAX_SPEECH_RATE:
            raise ValueError(
                f"Speech rate must be between {MIN_SPEECH_RATE} and {MAX_SPEECH_RATE}."
            )
        if bitrate not in BITRATES:
            raise ValueError("Bitrate must be 128, 192, 256, or 320.")
        output = params.get("output") or "both"
        if output not in OUTPUT_FORMATS:
            raise ValueError("Output must be mp3, m4b, or both.")
        front_matter = params.get("front_matter") or "skip"
        if front_matter not in ("keep", "skip"):
            raise ValueError("Front matter must be keep or skip.")

        job_id = uuid.uuid4().hex
        directory = self.data_dir / job_id
        paths = ProjectPaths.from_project_dir(directory / "project")
        for folder in paths.required_directories():
            folder.mkdir(parents=True, exist_ok=True)
        source = paths.source_dir / name
        source.write_bytes(data)

        settings = Settings(
            voice=voice,
            rate=rate,
            bitrate=bitrate,
            output_format=output,
            original_action="keep",
            project_dir=paths.project_dir,
        )
        options = ConversionOptions(
            non_interactive=True,
            source=source,
            title=(params.get("title") or "").strip()[:200] or None,
            author=(params.get("author") or "").strip()[:200] or None,
            front_matter=front_matter,
        )
        job = Job(job_id, name, settings, options, directory)
        with self.lock:
            self.jobs[job_id] = job
        self.pending.put(job_id)
        return job

    def _work(self) -> None:
        while True:
            job_id = self.pending.get()
            with self.lock:
                job = self.jobs.get(job_id)
                if job is None:
                    continue
                job.status = "running"
                self.current = job
            try:
                self._run(job)
                job.status = "done"
            except Exception as error:  # report every failure to the visitor
                job.status = "failed"
                job.error = str(error) or error.__class__.__name__
            finally:
                job.finished = time.time()
                with self.lock:
                    self.current = None

    def _run(self, job: Job) -> None:
        paths = ProjectPaths.from_project_dir(job.settings.project_dir)
        outcome = process_source(job.options.source, job.settings, [], False, paths, job.options)
        if outcome is not ConversionOutcome.COMPLETED:
            raise RuntimeError("The conversion did not complete.")

        books = [path for path in paths.finished_dir.iterdir() if path.is_dir()]
        if len(books) != 1:
            raise RuntimeError("Could not find the finished audiobook.")
        book_dir = books[0]
        downloads = job.directory / "downloads"
        downloads.mkdir(exist_ok=True)

        for m4b in sorted(book_dir.glob("*.m4b")):
            shutil.copy2(m4b, downloads / m4b.name)
            job.files.append(m4b.name)

        archive = downloads / f"{book_dir.name}.zip"
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_STORED) as bundle:
            for path in sorted(book_dir.rglob("*")):
                if path.is_file():
                    bundle.write(path, Path(book_dir.name) / path.relative_to(book_dir))
            for report in sorted(paths.reports_dir.glob("*.txt")):
                bundle.write(report, Path(book_dir.name) / report.name)
        job.files.append(archive.name)

        for report in sorted(paths.reports_dir.glob("*.txt")):
            shutil.copy2(report, downloads / report.name)
            job.files.append(report.name)

        # The audio now lives in downloads/, so drop the working copy.
        shutil.rmtree(paths.project_dir, ignore_errors=True)

    def _clean(self) -> None:
        while True:
            time.sleep(600)
            cutoff = time.time() - self.keep_seconds
            with self.lock:
                expired = [
                    job
                    for job in self.jobs.values()
                    if job.finished is not None and job.finished < cutoff
                ]
                for job in expired:
                    del self.jobs[job.id]
            for job in expired:
                shutil.rmtree(job.directory, ignore_errors=True)

    # ----- views ---------------------------------------------------------

    def get(self, job_id: str) -> Optional[Job]:
        with self.lock:
            return self.jobs.get(job_id)

    def describe(self, job: Job) -> dict:
        with self.lock:
            queued = [j for j in self.jobs.values() if j.status == "queued"]
            ahead = sum(1 for j in queued if j.created < job.created)
            if self.current is not None:
                ahead += 1
            return {
                "id": job.id,
                "filename": job.filename,
                "status": job.status,
                "error": job.error,
                "queue_position": ahead if job.status == "queued" else 0,
                "log": list(job.log),
                "files": [
                    {"name": name, "url": f"/api/jobs/{job.id}/files/{quote(name)}"}
                    for name in job.files
                ],
                "expires_in_hours": self.keep_seconds / 3600,
            }


def _available_voices() -> list[dict]:
    if speech_engine() == "espeak":
        voices = [{"id": ident, "name": f"{name} ({ident})"} for ident, name in get_espeak_voices()]
        preferred = ("en-us", "en-gb", "en")
    else:
        voices = [{"id": name, "name": name} for name in get_installed_voices()]
        preferred = (DEFAULT_VOICE, "Daniel", "Samantha", "Alex")
    if not voices:
        raise RuntimeError("No speech voices are installed on this server.")
    for wanted in reversed(preferred):
        for index, voice in enumerate(voices):
            if voice["id"] == wanted:
                voices.insert(0, voices.pop(index))
                break
    return voices


def make_handler(manager: JobManager, max_upload_bytes: int):
    class Handler(BaseHTTPRequestHandler):
        server_version = f"AudiobookMaker/{VERSION}"

        def log_message(self, format: str, *args) -> None:  # noqa: A002
            if not self.path.startswith("/api/jobs/") or "/files/" in self.path:
                super().log_message(format, *args)

        def _send(self, status: int, body: bytes, content_type: str, extra=None) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cache-Control", "no-store")
            for key, value in (extra or {}).items():
                self.send_header(key, value)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _json(self, status: int, payload: dict) -> None:
            self._send(status, json.dumps(payload).encode(), "application/json")

        def _error(self, status: int, message: str) -> None:
            self._json(status, {"error": message})

        def do_HEAD(self) -> None:
            self.do_GET()

        def do_GET(self) -> None:
            path = urlparse(self.path).path
            if path in ("/", "/index.html"):
                self._send(HTTPStatus.OK, INDEX_HTML.encode(), "text/html; charset=utf-8")
                return
            if path == "/api/config":
                self._json(
                    HTTPStatus.OK,
                    {
                        "version": VERSION,
                        "voices": manager.voices,
                        "rate": {
                            "min": MIN_SPEECH_RATE,
                            "max": MAX_SPEECH_RATE,
                            "default": DEFAULT_RATE if speech_engine() == "macos" else 175,
                        },
                        "bitrates": list(BITRATES),
                        "default_bitrate": DEFAULT_BITRATE,
                        "max_upload_mb": max_upload_bytes // (1024 * 1024),
                        "pdf": shutil.which("pdftotext") is not None,
                    },
                )
                return
            parts = path.strip("/").split("/")
            if len(parts) >= 3 and parts[:2] == ["api", "jobs"] and JOB_ID_PATTERN.match(parts[2]):
                job = manager.get(parts[2])
                if job is None:
                    self._error(HTTPStatus.NOT_FOUND, "This job was not found or has expired.")
                    return
                if len(parts) == 3:
                    self._json(HTTPStatus.OK, manager.describe(job))
                    return
                if len(parts) == 5 and parts[3] == "files":
                    self._download(job, parts[4])
                    return
            self._error(HTTPStatus.NOT_FOUND, "Not found.")

        def _download(self, job: Job, quoted_name: str) -> None:
            name = unquote(quoted_name)
            if name not in job.files:
                self._error(HTTPStatus.NOT_FOUND, "File not found.")
                return
            file_path = job.directory / "downloads" / name
            size = file_path.stat().st_size
            content_type = {
                ".m4b": "audio/mp4",
                ".zip": "application/zip",
                ".txt": "text/plain; charset=utf-8",
            }.get(file_path.suffix.lower(), "application/octet-stream")
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(size))
            self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{quote(name)}")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            if self.command == "HEAD":
                return
            with file_path.open("rb") as handle:
                shutil.copyfileobj(handle, self.wfile, 1024 * 1024)

        def do_POST(self) -> None:
            url = urlparse(self.path)
            if url.path != "/api/jobs":
                self._error(HTTPStatus.NOT_FOUND, "Not found.")
                return
            try:
                length = int(self.headers.get("Content-Length", ""))
            except ValueError:
                self._error(HTTPStatus.LENGTH_REQUIRED, "Upload size is missing.")
                return
            if length > max_upload_bytes:
                self._error(
                    HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                    f"Files must be at most {max_upload_bytes // (1024 * 1024)} MB.",
                )
                self.close_connection = True
                return
            data = self.rfile.read(length)
            params = {key: values[-1] for key, values in parse_qs(url.query).items()}
            try:
                job = manager.submit(params.get("filename", ""), data, params)
            except ValueError as error:
                self._error(HTTPStatus.BAD_REQUEST, str(error))
                return
            self._json(HTTPStatus.CREATED, manager.describe(job))

    return Handler


def parse_args(argv=None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=f"Audiobook Maker {VERSION} web server.",
    )
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="Address to listen on. Use 0.0.0.0 to accept visitors from other computers.",
    )
    parser.add_argument("--port", type=int, default=8000, help="Port to listen on (default 8000).")
    parser.add_argument(
        "--data-dir",
        type=Path,
        help="Folder for uploads and finished audiobooks (default: a temporary folder).",
    )
    parser.add_argument(
        "--max-upload-mb",
        type=int,
        default=100,
        help="Largest accepted upload in MB (default 100).",
    )
    parser.add_argument(
        "--keep-hours",
        type=float,
        default=24,
        help="Delete finished jobs after this many hours (default 24).",
    )
    return parser.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)
    for tool in ("ffmpeg", "ffprobe"):
        check_tool(tool)
    if shutil.which("say") is None and shutil.which("espeak-ng") is None:
        raise RuntimeError(
            "No speech engine found. Run on macOS, or install espeak-ng "
            "(for example: sudo apt install espeak-ng)."
        )

    data_dir = (
        args.data_dir.expanduser()
        if args.data_dir
        else Path(tempfile.mkdtemp(prefix="audiobook_web_"))
    )
    data_dir.mkdir(parents=True, exist_ok=True)

    manager = JobManager(data_dir, _available_voices(), args.keep_hours)
    server = ThreadingHTTPServer(
        (args.host, args.port), make_handler(manager, args.max_upload_mb * 1024 * 1024)
    )
    server.daemon_threads = True
    shown_host = "localhost" if args.host in ("127.0.0.1", "0.0.0.0", "") else args.host
    print(f"Audiobook Maker {VERSION} web server", flush=True)
    print(f"Speech engine: {'macOS' if speech_engine() == 'macos' else 'eSpeak NG'}", flush=True)
    print(f"Data folder: {data_dir}", flush=True)
    print(f"Open http://{shown_host}:{server.server_address[1]}/ in a browser.", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping.", flush=True)
    finally:
        server.server_close()
    return 0


INDEX_HTML = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Audiobook Maker</title>
<style>
:root {
  --bg: #f7f5f0; --panel: #ffffff; --text: #1f1d1a; --muted: #5f5a52;
  --border: #d9d3c7; --accent: #2f5d50; --accent-text: #ffffff;
  --error: #a02c2c; --ok: #2f6b3a; --log: #f1eee7;
  color-scheme: light dark;
}
@media (prefers-color-scheme: dark) {
  :root {
    --bg: #171614; --panel: #211f1c; --text: #ece8e1; --muted: #aaa398;
    --border: #3a3631; --accent: #7fbfa9; --accent-text: #10201b;
    --error: #ff8a80; --ok: #8fd19e; --log: #1b1a17;
  }
}
* { box-sizing: border-box; }
body { margin: 0; background: var(--bg); color: var(--text);
  font: 17px/1.5 -apple-system, BlinkMacSystemFont, "Segoe UI", system-ui, sans-serif; }
main { max-width: 720px; margin: 0 auto; padding: 32px 16px 64px; }
h1 { font-size: 1.9rem; margin: 0 0 4px; }
.lede { color: var(--muted); margin: 0 0 28px; }
section { background: var(--panel); border: 1px solid var(--border); border-radius: 12px;
  padding: 20px; margin-bottom: 20px; }
h2 { font-size: 1.15rem; margin: 0 0 14px; }
label { display: block; font-weight: 600; margin: 14px 0 4px; }
.hint { color: var(--muted); font-size: .9rem; font-weight: normal; }
input[type=text], input[type=number], select, input[type=file] {
  width: 100%; font: inherit; padding: 8px 10px; border-radius: 8px;
  border: 1px solid var(--border); background: var(--bg); color: var(--text); }
.row { display: grid; grid-template-columns: 1fr 1fr; gap: 0 16px; }
@media (max-width: 560px) { .row { grid-template-columns: 1fr; } }
fieldset { border: 0; padding: 0; margin: 14px 0 0; }
legend { font-weight: 600; padding: 0; margin-bottom: 4px; }
.choice { display: inline-flex; gap: 6px; align-items: center; margin-right: 18px; font-weight: normal; }
button { font: inherit; font-weight: 600; padding: 10px 20px; margin-top: 20px; border: 0;
  border-radius: 8px; background: var(--accent); color: var(--accent-text); cursor: pointer; }
button:disabled { opacity: .6; cursor: progress; }
:focus-visible { outline: 3px solid var(--accent); outline-offset: 2px; }
.status { font-weight: 600; }
.status.failed { color: var(--error); }
.status.done { color: var(--ok); }
.error { color: var(--error); font-weight: 600; }
pre { background: var(--log); border: 1px solid var(--border); border-radius: 8px; padding: 12px;
  max-height: 320px; overflow: auto; font-size: .85rem; white-space: pre-wrap; word-break: break-word; }
ul.files { padding-left: 20px; }
ul.files a { color: var(--accent); font-weight: 600; }
footer { color: var(--muted); font-size: .85rem; text-align: center; }
</style>
</head>
<body>
<main>
  <h1>Audiobook Maker</h1>
  <p class="lede">Turn a DRM-free PDF, TXT, DOCX, or EPUB book into a chaptered audiobook.</p>

  <section aria-labelledby="new-heading">
    <h2 id="new-heading">New audiobook</h2>
    <form id="form" novalidate>
      <label for="file">Book file <span class="hint" id="file-hint">PDF, TXT, DOCX, or EPUB</span></label>
      <input id="file" name="file" type="file" accept=".pdf,.txt,.docx,.epub" required aria-describedby="file-hint">

      <div class="row">
        <div>
          <label for="title">Title <span class="hint">optional</span></label>
          <input id="title" type="text" autocomplete="off" placeholder="Detected automatically">
        </div>
        <div>
          <label for="author">Author <span class="hint">optional</span></label>
          <input id="author" type="text" autocomplete="off" placeholder="Detected automatically">
        </div>
      </div>

      <div class="row">
        <div>
          <label for="voice">Voice</label>
          <select id="voice"></select>
        </div>
        <div>
          <label for="rate">Speech rate <span class="hint" id="rate-hint">words per minute</span></label>
          <input id="rate" type="number" step="5" aria-describedby="rate-hint">
        </div>
      </div>

      <div class="row">
        <div>
          <label for="bitrate">MP3 bitrate</label>
          <select id="bitrate"></select>
        </div>
        <div>
          <label for="front">Front matter <span class="hint">copyright, contents, and so on</span></label>
          <select id="front">
            <option value="skip">Skip it</option>
            <option value="keep">Read it aloud</option>
          </select>
        </div>
      </div>

      <fieldset>
        <legend>Output</legend>
        <label class="choice"><input type="radio" name="output" value="both" checked> M4B and MP3 chapters</label>
        <label class="choice"><input type="radio" name="output" value="m4b"> M4B only</label>
        <label class="choice"><input type="radio" name="output" value="mp3"> MP3 chapters only</label>
      </fieldset>

      <p id="form-error" class="error" role="alert" hidden></p>
      <button id="submit" type="submit">Create audiobook</button>
    </form>
  </section>

  <section id="job" aria-labelledby="job-heading" hidden>
    <h2 id="job-heading">Progress</h2>
    <p><span id="job-name"></span>: <span id="job-status" class="status" role="status" aria-live="polite"></span></p>
    <p id="job-error" class="error" role="alert" hidden></p>
    <div id="downloads" hidden>
      <h3>Downloads</h3>
      <ul class="files" id="file-list"></ul>
      <p class="hint" id="expiry"></p>
    </div>
    <details open>
      <summary>Conversion log</summary>
      <pre id="log" tabindex="0" aria-label="Conversion log"></pre>
    </details>
  </section>

  <footer id="footer"></footer>
</main>
<script>
const $ = (id) => document.getElementById(id);
let config = null;
let timer = null;

async function loadConfig() {
  const response = await fetch("/api/config");
  config = await response.json();
  for (const voice of config.voices) $("voice").add(new Option(voice.name, voice.id));
  for (const rate of config.bitrates) {
    $("bitrate").add(new Option(rate + " kbps" + (rate === config.default_bitrate ? " (recommended)" : ""), rate));
  }
  $("bitrate").value = config.default_bitrate;
  $("rate").min = config.rate.min; $("rate").max = config.rate.max; $("rate").value = config.rate.default;
  $("rate-hint").textContent = `words per minute, ${config.rate.min} to ${config.rate.max}`;
  $("file-hint").textContent = (config.pdf ? "PDF, TXT, DOCX, or EPUB" : "TXT, DOCX, or EPUB") +
    `, up to ${config.max_upload_mb} MB`;
  if (!config.pdf) $("file").accept = ".txt,.docx,.epub";
  $("footer").textContent = "Audiobook Maker " + config.version;
  const saved = location.hash.slice(1);
  if (/^[0-9a-f]{32}$/.test(saved)) watch(saved);
}

function showFormError(message) {
  $("form-error").textContent = message;
  $("form-error").hidden = !message;
}

$("form").addEventListener("submit", async (event) => {
  event.preventDefault();
  showFormError("");
  const file = $("file").files[0];
  if (!file) { showFormError("Choose a book file first."); $("file").focus(); return; }
  if (file.size > config.max_upload_mb * 1024 * 1024) {
    showFormError(`That file is larger than ${config.max_upload_mb} MB.`); return;
  }
  const params = new URLSearchParams({
    filename: file.name, voice: $("voice").value, rate: $("rate").value,
    bitrate: $("bitrate").value, front_matter: $("front").value,
    output: document.querySelector("input[name=output]:checked").value,
    title: $("title").value, author: $("author").value,
  });
  $("submit").disabled = true;
  $("submit").textContent = "Uploading…";
  try {
    const response = await fetch("/api/jobs?" + params, { method: "POST", body: file });
    const payload = await response.json();
    if (!response.ok) throw new Error(payload.error || "Upload failed.");
    location.hash = payload.id;
    watch(payload.id, payload);
    $("job-heading").focus();
  } catch (error) {
    showFormError(error.message);
  } finally {
    $("submit").disabled = false;
    $("submit").textContent = "Create audiobook";
  }
});

function describe(job) {
  if (job.status === "queued") return job.queue_position
    ? `Waiting — ${job.queue_position} ahead in the queue` : "Waiting to start";
  if (job.status === "running") return "Converting…";
  if (job.status === "done") return "Finished";
  return "Failed";
}

function render(job) {
  $("job").hidden = false;
  $("job-name").textContent = job.filename;
  const label = describe(job);
  if ($("job-status").textContent !== label) $("job-status").textContent = label;
  $("job-status").className = "status " + job.status;
  $("job-error").hidden = !job.error;
  $("job-error").textContent = job.error || "";
  const log = $("log");
  const atBottom = log.scrollHeight - log.scrollTop - log.clientHeight < 40;
  log.textContent = job.log.join("\n");
  if (atBottom) log.scrollTop = log.scrollHeight;
  if (job.files.length) {
    const list = $("file-list");
    list.replaceChildren(...job.files.map((file) => {
      const item = document.createElement("li");
      const link = document.createElement("a");
      link.href = file.url; link.textContent = file.name; link.download = file.name;
      item.append(link);
      return item;
    }));
    $("expiry").textContent = `Files are deleted from the server after ${job.expires_in_hours} hours.`;
    $("downloads").hidden = false;
  } else {
    $("downloads").hidden = true;
  }
}

function watch(id, first) {
  clearTimeout(timer);
  if (first) render(first);
  const poll = async () => {
    try {
      const response = await fetch("/api/jobs/" + id);
      const job = await response.json();
      if (!response.ok) {
        $("job").hidden = false;
        $("job-status").textContent = job.error || "Not found";
        $("job-status").className = "status failed";
        return;
      }
      render(job);
      if (job.status === "queued" || job.status === "running") timer = setTimeout(poll, 1500);
    } catch {
      timer = setTimeout(poll, 4000);
    }
  };
  poll();
}

$("job-heading").tabIndex = -1;
loadConfig();
</script>
</body>
</html>
"""


if __name__ == "__main__":
    raise SystemExit(main())
