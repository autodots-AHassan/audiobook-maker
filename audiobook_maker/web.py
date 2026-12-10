"""Browser front end for Audiobook Maker.

Run ``audiobook-web`` and open the printed address. The flow mirrors the
interactive command-line app:

1. Upload a book. The server extracts and analyses it in the background.
2. Review the suggested title and author, and choose which front-matter
   sections to read aloud.
3. Choose the voice (with a preview), speech rate, bitrate, output format,
   and worker count, then start the conversion.
4. Follow progress and download the M4B, a ZIP of every file, and the report.

Conversions run one at a time in a queue. Each job has its own private
project folder and an unguessable id, and is deleted after ``--keep-hours``.
"""

import argparse
import json
import os
import queue
import re
import shutil
import tempfile
import threading
import time
import uuid
import zipfile
from collections import OrderedDict
from dataclasses import asdict, dataclass, field
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files as package_files
from pathlib import Path
from typing import Any, Optional
from urllib.parse import parse_qs, quote, unquote, urlparse

from .audio import create_audio_from_text
from .common import (
    DEFAULT_BITRATE,
    DEFAULT_RATE,
    MAX_SPEECH_RATE,
    MIN_SPEECH_RATE,
    SUPPORTED_EXTENSIONS,
    VERSION,
    ConversionOptions,
    ProjectPaths,
    Settings,
    check_tool,
    set_progress_listener,
    set_say_listener,
)
from .pipeline import ConversionOutcome, analyse_source, process_source
from .system import check_speech_engine, list_voices, speech_engine_name

BITRATES = (128, 192, 256, 320)
OUTPUT_FORMATS = ("mp3", "m4b", "both")
JOB_ID_PATTERN = re.compile(r"^[0-9a-f]{32}$")
MAX_LOG_LINES = 2000
MAX_JSON_BYTES = 64 * 1024
MAX_TEXT_FIELD = 200
ANALYSIS_THREAD_PREFIX = "audiobook-web-analyse"
PREVIEW_TEXT = (
    "Hello. This is a short preview of how your audiobook will sound "
    "with this voice and speech rate."
)
ACTIVE_STATES = {"analysing", "queued", "running"}

STATIC_FILES = {
    "app.css": "text/css; charset=utf-8",
    "app.js": "text/javascript; charset=utf-8",
    "theme.js": "text/javascript; charset=utf-8",
}

# Every script and style is a same-origin file, so the policy needs no
# 'unsafe-inline', nonces, or hashes. The page never writes HTML strings
# into the DOM, so Trusted Types can be required as well.
SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
        "media-src 'self'; connect-src 'self'; object-src 'none'; base-uri 'none'; "
        "form-action 'self'; frame-ancestors 'none'; require-trusted-types-for 'script'"
    ),
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "Permissions-Policy": "camera=(), geolocation=(), microphone=()",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Cross-Origin-Opener-Policy": "same-origin",
}


def _static(name: str) -> bytes:
    return package_files("audiobook_maker").joinpath("web_static", name).read_bytes()


@dataclass
class DownloadFile:
    name: str
    label: str
    size: int


@dataclass
class Job:
    id: str
    filename: str
    directory: Path
    paths: ProjectPaths
    source: Path
    status: str = "analysing"
    error: Optional[str] = None
    analysis: Optional[dict] = None
    settings: Optional[Settings] = None
    options: Optional[ConversionOptions] = None
    log: list[str] = field(default_factory=list)
    files: list[DownloadFile] = field(default_factory=list)
    progress_done: int = 0
    progress_total: int = 0
    created: float = field(default_factory=time.time)
    updated: float = field(default_factory=time.time)


class RequestError(ValueError):
    """A visitor-facing validation error."""


def _text_field(payload: dict, key: str) -> Optional[str]:
    value = payload.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise RequestError(f"{key.capitalize()} must be text.")
    value = " ".join(value.split())
    if len(value) > MAX_TEXT_FIELD:
        raise RequestError(f"{key.capitalize()} must be at most {MAX_TEXT_FIELD} characters.")
    return value or None


def _int_field(payload: dict, key: str, default: Optional[int]) -> Optional[int]:
    value = payload.get(key, default)
    if value in (None, ""):
        return default
    try:
        return int(value)
    except (TypeError, ValueError) as error:
        raise RequestError(f"{key.capitalize()} must be a whole number.") from error


class JobManager:
    def __init__(
        self,
        data_dir: Path,
        voices: list[dict],
        keep_hours: float,
        max_workers: Optional[int] = None,
    ) -> None:
        self.data_dir = data_dir
        self.voices = voices
        self.voice_ids = {voice["id"] for voice in voices}
        self.keep_seconds = keep_hours * 3600
        self.max_workers = max(1, max_workers or os.cpu_count() or 1)
        self.jobs: dict[str, Job] = {}
        self.pending: "queue.Queue[str]" = queue.Queue()
        self.lock = threading.Lock()
        self.current: Optional[Job] = None
        self.analysis_slots = threading.BoundedSemaphore(2)
        self.preview_slots = threading.BoundedSemaphore(2)
        self.preview_cache: "OrderedDict[tuple[str, int], bytes]" = OrderedDict()
        set_say_listener(self._log)
        set_progress_listener(self._progress)
        threading.Thread(target=self._work, name="audiobook-web-worker", daemon=True).start()
        threading.Thread(target=self._clean, name="audiobook-web-cleaner", daemon=True).start()

    # ----- conversion output hooks --------------------------------------

    def _log(self, message: str) -> None:
        # Analysis runs beside conversions; its messages are summarised in
        # the analysis result instead of the conversion log.
        if threading.current_thread().name.startswith(ANALYSIS_THREAD_PREFIX):
            return
        with self.lock:
            job = self.current
            if job is None:
                print(message, flush=True)
                return
            job.log.extend(message.splitlines() or [""])
            if len(job.log) > MAX_LOG_LINES:
                del job.log[: len(job.log) - MAX_LOG_LINES]
            job.updated = time.time()

    def _progress(self, done: int, total: int) -> None:
        with self.lock:
            if self.current is not None:
                self.current.progress_done = done
                self.current.progress_total = total

    # ----- step 1: upload and analyse -----------------------------------

    def upload(self, filename: str, data: bytes) -> Job:
        name = Path(filename.replace("\\", "/")).name.strip()
        if not name or name.startswith("."):
            raise RequestError("The uploaded file needs a name.")
        suffix = Path(name).suffix.lower()
        if suffix not in SUPPORTED_EXTENSIONS:
            raise RequestError("Unsupported file type. Choose a PDF, TXT, DOCX, or EPUB book.")
        if suffix == ".pdf" and shutil.which("pdftotext") is None:
            raise RequestError("PDF books are not supported on this server.")
        if not data:
            raise RequestError("The chosen file is empty.")

        job_id = uuid.uuid4().hex
        directory = self.data_dir / job_id
        paths = ProjectPaths.from_project_dir(directory / "project")
        for folder in paths.required_directories():
            folder.mkdir(parents=True, exist_ok=True)
        source = paths.source_dir / name
        source.write_bytes(data)

        job = Job(job_id, name, directory, paths, source)
        with self.lock:
            self.jobs[job_id] = job
        threading.Thread(
            target=self._analyse,
            args=(job,),
            name=f"{ANALYSIS_THREAD_PREFIX}-{job_id[:8]}",
            daemon=True,
        ).start()
        return job

    def _analyse(self, job: Job) -> None:
        with self.analysis_slots:
            try:
                analysis = analyse_source(job.source, Settings(), job.paths)
                result = asdict(analysis)
                status, error = "ready", None
            except Exception as exc:  # report every failure to the visitor
                result, status = None, "failed"
                error = f"The book could not be read. {exc}".strip()
        with self.lock:
            job.analysis, job.status, job.error = result, status, error
            job.updated = time.time()

    # ----- step 2: start conversion -------------------------------------

    def start(self, job: Job, payload: Any) -> None:
        if not isinstance(payload, dict):
            raise RequestError("Send the conversion settings as a JSON object.")
        voice = payload.get("voice") or self.voices[0]["id"]
        if voice not in self.voice_ids:
            raise RequestError("Choose one of the listed voices.")
        rate = _int_field(payload, "rate", DEFAULT_RATE)
        if not MIN_SPEECH_RATE <= rate <= MAX_SPEECH_RATE:
            raise RequestError(
                f"Speech rate must be between {MIN_SPEECH_RATE} and {MAX_SPEECH_RATE}."
            )
        bitrate = _int_field(payload, "bitrate", DEFAULT_BITRATE)
        if bitrate not in BITRATES:
            raise RequestError("Bitrate must be 128, 192, 256, or 320.")
        output = payload.get("output") or "both"
        if output not in OUTPUT_FORMATS:
            raise RequestError("Output must be mp3, m4b, or both.")
        workers = _int_field(payload, "workers", None)
        if workers is not None and not 1 <= workers <= self.max_workers:
            raise RequestError(f"Workers must be between 1 and {self.max_workers}.")

        with self.lock:
            if job.status != "ready" or job.analysis is None:
                raise RequestError("This book is not ready to convert.")
            front_count = len(job.analysis["front_sections"])

        keep = payload.get("front_matter", [])
        if not isinstance(keep, list) or not all(
            isinstance(index, int) and 0 <= index < front_count for index in keep
        ):
            raise RequestError("Front matter choices do not match this book.")

        settings = Settings(
            voice=voice,
            rate=rate,
            bitrate=bitrate,
            output_format=output,
            original_action="keep",
            project_dir=job.paths.project_dir,
            verbosity="detailed",
            # Visitors follow progress in the page, so the server stays silent.
            spoken_prompts=False,
            spoken_progress=False,
            spoken_completion=False,
            completion_sound=False,
            notifications=False,
        )
        options = ConversionOptions(
            non_interactive=True,
            source=job.source,
            title=_text_field(payload, "title"),
            author=_text_field(payload, "author"),
            front_matter="skip",
            front_matter_keep=tuple(sorted(set(keep))),
            jobs=workers,
        )
        with self.lock:
            if job.status != "ready":
                raise RequestError("This book is not ready to convert.")
            job.settings, job.options = settings, options
            job.status, job.updated = "queued", time.time()
        self.pending.put(job.id)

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
                status, error = "done", None
            except Exception as exc:  # report every failure to the visitor
                status, error = "failed", str(exc) or exc.__class__.__name__
            with self.lock:
                job.status, job.error = status, error
                job.updated = time.time()
                self.current = None

    def _run(self, job: Job) -> None:
        paths = job.paths
        outcome = process_source(job.source, job.settings, [], True, paths, job.options)
        if outcome is not ConversionOutcome.COMPLETED:
            raise RuntimeError("The conversion did not complete.")

        books = [path for path in paths.finished_dir.iterdir() if path.is_dir()]
        if len(books) != 1:
            raise RuntimeError("Could not find the finished audiobook.")
        book_dir = books[0]
        downloads = job.directory / "downloads"
        downloads.mkdir(exist_ok=True)
        reports = sorted(paths.reports_dir.glob("*.txt"))
        found: list[DownloadFile] = []

        for m4b in sorted(book_dir.glob("*.m4b")):
            shutil.copy2(m4b, downloads / m4b.name)
            found.append(DownloadFile(m4b.name, "M4B audiobook", m4b.stat().st_size))

        archive = downloads / f"{book_dir.name}.zip"
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_STORED) as bundle:
            for path in sorted(book_dir.rglob("*")):
                if path.is_file():
                    bundle.write(path, Path(book_dir.name) / path.relative_to(book_dir))
            for report in reports:
                bundle.write(report, Path(book_dir.name) / report.name)
        mp3_label = "MP3 chapters and all files (ZIP)"
        if job.settings.output_format == "m4b":
            mp3_label = "All files (ZIP)"
        found.append(DownloadFile(archive.name, mp3_label, archive.stat().st_size))

        for report in reports:
            shutil.copy2(report, downloads / report.name)
            found.append(DownloadFile(report.name, "Conversion report", report.stat().st_size))

        with self.lock:
            job.files = found
        # The audio now lives in downloads/, so drop the working copy.
        shutil.rmtree(paths.project_dir, ignore_errors=True)

    # ----- voice preview -------------------------------------------------

    def preview(self, voice: str, rate: int) -> bytes:
        if voice not in self.voice_ids:
            raise RequestError("Choose one of the listed voices.")
        if not MIN_SPEECH_RATE <= rate <= MAX_SPEECH_RATE:
            raise RequestError(
                f"Speech rate must be between {MIN_SPEECH_RATE} and {MAX_SPEECH_RATE}."
            )
        key = (voice, rate)
        with self.lock:
            if key in self.preview_cache:
                self.preview_cache.move_to_end(key)
                return self.preview_cache[key]

        with self.preview_slots, tempfile.TemporaryDirectory(prefix="audiobook_preview_") as temp:
            temp_dir = Path(temp)
            text_file = temp_dir / "preview.txt"
            text_file.write_text(PREVIEW_TEXT, encoding="utf-8")
            mp3_file = temp_dir / "preview.mp3"
            settings = Settings(voice=voice, rate=rate, bitrate=128)
            create_audio_from_text(text_file, mp3_file, temp_dir, settings, PREVIEW_TEXT)
            audio = mp3_file.read_bytes()

        with self.lock:
            self.preview_cache[key] = audio
            while len(self.preview_cache) > 64:
                self.preview_cache.popitem(last=False)
        return audio

    # ----- housekeeping and views ---------------------------------------

    def _clean(self) -> None:
        while True:
            time.sleep(600)
            self.remove_expired()

    def remove_expired(self, now: Optional[float] = None) -> None:
        cutoff = (now or time.time()) - self.keep_seconds
        with self.lock:
            expired = [
                job
                for job in self.jobs.values()
                if job.status not in ACTIVE_STATES and job.updated < cutoff
            ]
            for job in expired:
                del self.jobs[job.id]
        for job in expired:
            shutil.rmtree(job.directory, ignore_errors=True)

    def get(self, job_id: str) -> Optional[Job]:
        with self.lock:
            return self.jobs.get(job_id)

    def describe(self, job: Job) -> dict:
        with self.lock:
            ahead = 0
            if job.status == "queued":
                ahead = sum(
                    1
                    for other in self.jobs.values()
                    if other.status == "queued" and other.created < job.created
                )
                ahead += 1 if self.current is not None else 0
            return {
                "id": job.id,
                "filename": job.filename,
                "status": job.status,
                "error": job.error,
                "analysis": job.analysis,
                "queue_position": ahead,
                "progress": {"done": job.progress_done, "total": job.progress_total},
                "log": list(job.log),
                "files": [
                    {
                        "name": item.name,
                        "label": item.label,
                        "size": item.size,
                        "url": f"/api/jobs/{job.id}/files/{quote(item.name)}",
                    }
                    for item in job.files
                ],
                "expires_in_hours": self.keep_seconds / 3600,
            }

    def config(self, max_upload_bytes: int) -> dict:
        return {
            "version": VERSION,
            "engine": speech_engine_name(),
            "voices": self.voices,
            "rate": {"min": MIN_SPEECH_RATE, "max": MAX_SPEECH_RATE, "default": DEFAULT_RATE},
            "bitrates": list(BITRATES),
            "default_bitrate": DEFAULT_BITRATE,
            "max_workers": self.max_workers,
            "max_upload_mb": max_upload_bytes // (1024 * 1024),
            "pdf": shutil.which("pdftotext") is not None,
            "keep_hours": self.keep_seconds / 3600,
        }


def make_handler(manager: JobManager, max_upload_bytes: int):
    class Handler(BaseHTTPRequestHandler):
        server_version = f"AudiobookMaker/{VERSION}"
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args) -> None:  # noqa: A002
            path = getattr(self, "path", "")
            if path.startswith("/api/jobs/") and "/files/" not in path:
                return  # status polling would flood the console
            super().log_message(format, *args)

        # ----- responses ---------------------------------------------

        def _headers(self, status: int, content_type: str, length: int, extra=None) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(length))
            for key, value in SECURITY_HEADERS.items():
                self.send_header(key, value)
            for key, value in (extra or {}).items():
                self.send_header(key, value)
            self.end_headers()

        def _send(self, status: int, body: bytes, content_type: str, extra=None) -> None:
            headers = {"Cache-Control": "no-store", **(extra or {})}
            self._headers(status, content_type, len(body), headers)
            if self.command != "HEAD":
                self.wfile.write(body)

        def _json(self, status: int, payload: dict) -> None:
            self._send(status, json.dumps(payload).encode(), "application/json")

        def _error(self, status: int, message: str) -> None:
            self._json(status, {"error": message})

        def _job_from(self, parts: list[str]) -> Optional[Job]:
            job = manager.get(parts[2])
            if job is None:
                self._error(HTTPStatus.NOT_FOUND, "This book was not found or has expired.")
            return job

        def _read_body(self, limit: int) -> Optional[bytes]:
            try:
                length = int(self.headers.get("Content-Length", ""))
            except ValueError:
                self._error(HTTPStatus.LENGTH_REQUIRED, "The upload size is missing.")
                return None
            if length > limit:
                self.close_connection = True
                self._error(
                    HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                    f"Files must be at most {limit // (1024 * 1024)} MB."
                    if limit >= 1024 * 1024
                    else "The request is too large.",
                )
                return None
            return self.rfile.read(length)

        # ----- routes ------------------------------------------------

        def do_HEAD(self) -> None:
            self.do_GET()

        def do_GET(self) -> None:
            url = urlparse(self.path)
            path = url.path
            if path in ("/", "/index.html"):
                self._send(HTTPStatus.OK, _static("index.html"), "text/html; charset=utf-8")
                return
            if path.startswith("/static/") and path[8:] in STATIC_FILES:
                name = path[8:]
                self._send(HTTPStatus.OK, _static(name), STATIC_FILES[name])
                return
            if path == "/api/config":
                self._json(HTTPStatus.OK, manager.config(max_upload_bytes))
                return
            if path == "/api/preview":
                params = {key: values[-1] for key, values in parse_qs(url.query).items()}
                try:
                    rate = int(params.get("rate", DEFAULT_RATE))
                    audio = manager.preview(params.get("voice", ""), rate)
                except (RequestError, ValueError) as error:
                    self._error(HTTPStatus.BAD_REQUEST, str(error))
                    return
                except Exception as error:
                    self._error(HTTPStatus.INTERNAL_SERVER_ERROR, f"Preview failed. {error}")
                    return
                self._send(
                    HTTPStatus.OK, audio, "audio/mpeg", {"Cache-Control": "private, max-age=3600"}
                )
                return
            parts = path.strip("/").split("/")
            if len(parts) >= 3 and parts[:2] == ["api", "jobs"] and JOB_ID_PATTERN.match(parts[2]):
                job = self._job_from(parts)
                if job is None:
                    return
                if len(parts) == 3:
                    self._json(HTTPStatus.OK, manager.describe(job))
                    return
                if len(parts) == 5 and parts[3] == "files":
                    self._download(job, unquote(parts[4]))
                    return
            self._error(HTTPStatus.NOT_FOUND, "Not found.")

        def _download(self, job: Job, name: str) -> None:
            with manager.lock:
                known = {item.name for item in job.files}
            if name not in known:
                self._error(HTTPStatus.NOT_FOUND, "File not found.")
                return
            file_path = job.directory / "downloads" / name
            content_type = {
                ".m4b": "audio/mp4",
                ".zip": "application/zip",
                ".txt": "text/plain; charset=utf-8",
            }.get(file_path.suffix.lower(), "application/octet-stream")
            self._headers(
                HTTPStatus.OK,
                content_type,
                file_path.stat().st_size,
                {"Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}"},
            )
            if self.command == "HEAD":
                return
            with file_path.open("rb") as handle:
                shutil.copyfileobj(handle, self.wfile, 1024 * 1024)

        def do_POST(self) -> None:
            url = urlparse(self.path)
            parts = url.path.strip("/").split("/")
            if url.path == "/api/books":
                data = self._read_body(max_upload_bytes)
                if data is None:
                    return
                params = {key: values[-1] for key, values in parse_qs(url.query).items()}
                try:
                    job = manager.upload(params.get("filename", ""), data)
                except RequestError as error:
                    self._error(HTTPStatus.BAD_REQUEST, str(error))
                    return
                self._json(HTTPStatus.CREATED, manager.describe(job))
                return
            if (
                len(parts) == 4
                and parts[:2] == ["api", "jobs"]
                and JOB_ID_PATTERN.match(parts[2])
                and parts[3] == "start"
            ):
                body = self._read_body(MAX_JSON_BYTES)
                if body is None:
                    return
                job = self._job_from(parts)
                if job is None:
                    return
                try:
                    manager.start(job, json.loads(body or b"{}"))
                except json.JSONDecodeError:
                    self._error(HTTPStatus.BAD_REQUEST, "The settings were not valid JSON.")
                    return
                except RequestError as error:
                    self._error(HTTPStatus.BAD_REQUEST, str(error))
                    return
                self._json(HTTPStatus.ACCEPTED, manager.describe(job))
                return
            self._error(HTTPStatus.NOT_FOUND, "Not found.")

    return Handler


def parse_args(argv=None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=f"Audiobook Maker {VERSION} web server.")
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
        "--max-upload-mb", type=int, default=100, help="Largest accepted upload in MB."
    )
    parser.add_argument(
        "--keep-hours",
        type=float,
        default=24,
        help="Delete books and audiobooks this many hours after their last activity.",
    )
    parser.add_argument(
        "--max-workers",
        type=int,
        help="Most tracks one conversion may process at once (default: number of CPU cores).",
    )
    return parser.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)
    for tool in ("ffmpeg", "ffprobe"):
        check_tool(tool)
    check_speech_engine()

    data_dir = (
        args.data_dir.expanduser()
        if args.data_dir
        else Path(tempfile.mkdtemp(prefix="audiobook_web_"))
    )
    data_dir.mkdir(parents=True, exist_ok=True)

    voices = [{"id": identifier, "name": label} for identifier, label in list_voices()]
    manager = JobManager(data_dir, voices, args.keep_hours, args.max_workers)
    server = ThreadingHTTPServer(
        (args.host, args.port), make_handler(manager, args.max_upload_mb * 1024 * 1024)
    )
    server.daemon_threads = True
    shown_host = "localhost" if args.host in ("127.0.0.1", "0.0.0.0", "") else args.host
    print(f"Audiobook Maker {VERSION} web server", flush=True)
    print(f"Speech engine: {speech_engine_name()} ({len(voices)} voices)", flush=True)
    print(f"Data folder: {data_dir}", flush=True)
    print(f"Open http://{shown_host}:{server.server_address[1]}/ in a browser.", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping.", flush=True)
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
