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
For a password, HTTPS or a public address, run it behind Caddy (deploy/Caddyfile).
"""

import argparse
import errno
import json
import os
import queue
import re
import shutil
import sys
import tempfile
import threading
import time
import uuid
import zipfile
from collections import OrderedDict
from contextvars import ContextVar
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
    TRACK_CANCEL,
    VERSION,
    ConversionOptions,
    ProjectPaths,
    Settings,
    check_tool,
    set_progress_listener,
    set_say_listener,
)
from .guide import render_page
from .pipeline import ConversionOutcome
from .settings import web_settings_path
from .system import check_speech_engine, list_voices, speech_engine_name, web_data_dir
from .web_input import analyse_source, process_source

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
ACTIVE_STATES = {"analysing", "queued", "running", "cancelling"}
FINISHED_STATES = {"done", "failed", "cancelled"}
# Books that were uploaded but never started are removed after an hour.
UNSTARTED_SECONDS = 3600
# Keep this much disk free beyond every limit, for the system and temporary files.
DISK_RESERVE_BYTES = 512 * 1024 * 1024
UPLOAD_CHUNK = 1024 * 1024
LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost"}
# Seconds a visitor may stay silent before the connection is closed.
REQUEST_TIMEOUT = 60
STATE_FILE = "job.json"
SAVED_STATES = {"ready", "queued", "done", "failed"}
INTERRUPTED = "The server restarted before this book finished. Upload it again."
# Set while a voice preview runs, so its messages stay out of conversion logs.
QUIET = ContextVar("audiobook_web_quiet", default=False)


def host_name(header: str) -> str:
    """The host name from a Host header or URL authority, without the port."""
    value = header.strip().lower()
    if value.startswith("["):
        return value[1 : value.find("]")] if "]" in value else value
    return value.rsplit(":", 1)[0] if value.count(":") == 1 else value


def allowed_host_names(bind_host: str, extra: list[str]) -> Optional[set[str]]:
    """Host names the server answers to, or None to answer to any.

    A server on this computer only answers to its own names, so a web page
    cannot reach it through a domain that points at 127.0.0.1 (DNS rebinding).
    """
    if extra:
        return LOOPBACK_HOSTS | {host_name(name) for name in extra}
    if host_name(bind_host) in LOOPBACK_HOSTS:
        return set(LOOPBACK_HOSTS)
    return None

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
    log_total: int = 0
    files: list[DownloadFile] = field(default_factory=list)
    progress_done: int = 0
    progress_total: int = 0
    cancel: threading.Event = field(default_factory=threading.Event)
    created: float = field(default_factory=time.time)
    updated: float = field(default_factory=time.time)
    reserved: int = 0


class RequestError(ValueError):
    """A visitor-facing error, sent with ``status`` (400 by default)."""

    def __init__(self, message: str, status: int = HTTPStatus.BAD_REQUEST) -> None:
        super().__init__(message)
        self.status = status


def _folder_size(folder: Path) -> int:
    total = 0
    for root, _dirs, names in os.walk(folder):
        for name in names:
            try:
                total += os.lstat(os.path.join(root, name)).st_size
            except OSError:
                pass  # removed while counting
    return total


def estimate_output_bytes(words: int, rate: int, bitrate: int, output: str) -> int:
    """A generous estimate of the disk a conversion needs at its peak.

    Finished audio is copied into the downloads folder and a ZIP before the
    working copy is removed, so allow three copies of each format.
    """
    seconds = words / max(rate, 1) * 60
    audio = int(seconds * bitrate * 1000 / 8)
    formats = 2 if output == "both" else 1
    return audio * formats * 3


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


def _int_field(payload: dict, key: str, default: int) -> int:
    value = payload.get(key, default)
    if value is None or value == "":
        return default
    if type(value) not in (int, str):
        raise RequestError(f"{key.capitalize()} must be a whole number.")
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
        max_storage_bytes: Optional[int] = None,
        max_queue: int = 10,
    ) -> None:
        self.data_dir = data_dir
        self.voices = voices
        self.voice_ids = {voice["id"] for voice in voices}
        self.keep_seconds = keep_hours * 3600
        self.max_workers = max(1, max_workers or os.cpu_count() or 1)
        self.max_storage_bytes = max_storage_bytes or None
        self.max_queue = max(1, max_queue)
        # Space promised to uploads and conversions that have not written it yet.
        self.reserved = 0
        self.uploading = 0
        self.lock = threading.Lock()
        self.jobs: dict[str, Job] = {}
        self.removed_on_start = 0
        self._restore()
        self.pending: "queue.Queue[str]" = queue.Queue()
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
        if QUIET.get() or threading.current_thread().name.startswith(ANALYSIS_THREAD_PREFIX):
            return
        with self.lock:
            job = self.current
            if job is None:
                print(message, flush=True)
                return
            lines = message.splitlines() or [""]
            job.log.extend(lines)
            job.log_total += len(lines)
            if len(job.log) > MAX_LOG_LINES:
                del job.log[: len(job.log) - MAX_LOG_LINES]
            job.updated = time.time()

    def _progress(self, done: int, total: int) -> None:
        with self.lock:
            if self.current is not None:
                self.current.progress_done = done
                self.current.progress_total = total

    # ----- step 1: upload and analyse -----------------------------------

    def _save(self, job: Job) -> None:
        """Keep a book's state in its folder, so it survives a restart."""
        with self.lock:
            if job.status not in SAVED_STATES:
                return
            state = {
                "filename": job.filename,
                "status": job.status,
                "error": job.error,
                "analysis": job.analysis,
                "files": [asdict(item) for item in job.files],
                "log": job.log,
                "log_total": job.log_total,
                "created": job.created,
                "updated": job.updated,
            }
            text = json.dumps(state, default=str)
        path = job.directory / STATE_FILE
        temporary = path.with_name(f".{STATE_FILE}.tmp")
        try:
            temporary.write_text(text, encoding="utf-8")
            os.replace(temporary, path)
        except OSError:
            pass  # cancelled and removed meanwhile, or the disk is full

    def _restore(self) -> None:
        """Bring back books saved by an earlier run, and delete what cannot be used."""
        for folder in self.data_dir.iterdir():
            if not (
                folder.is_dir() and not folder.is_symlink() and JOB_ID_PATTERN.match(folder.name)
            ):
                continue
            job = self._load(folder)
            if job is None:
                shutil.rmtree(folder, ignore_errors=True)
                self.removed_on_start += 1
            else:
                self.jobs[job.id] = job

    def _load(self, folder: Path) -> Optional[Job]:
        try:
            state = json.loads((folder / STATE_FILE).read_text(encoding="utf-8"))
            name, status = state["filename"], state["status"]
            files = [DownloadFile(**item) for item in state["files"]]
        except (OSError, ValueError, KeyError, TypeError):
            return None
        if status not in SAVED_STATES or Path(str(name)).name != name:
            return None
        paths = ProjectPaths.from_project_dir(folder / "project")
        job = Job(folder.name, name, folder, paths, paths.source_dir / name)
        job.error, job.analysis = state.get("error"), state.get("analysis")
        job.log = [str(line) for line in state.get("log") or []][-MAX_LOG_LINES:]
        job.log_total = int(state.get("log_total") or len(job.log))
        job.created = float(state.get("created") or time.time())
        job.updated = float(state.get("updated") or time.time())
        downloads = folder / "downloads"
        if status == "done" and all((downloads / item.name).is_file() for item in files):
            job.status, job.files = "done", files
        elif status == "ready" and job.source.is_file() and job.analysis is not None:
            job.status = "ready"
        elif status == "failed" and job.analysis is None:
            job.status = "failed"  # the book could not be read; nothing else to keep
        else:
            # Stopped part way, or its files are gone: keep only the message.
            for item in folder.iterdir():
                if item.name != STATE_FILE:
                    if item.is_dir() and not item.is_symlink():
                        shutil.rmtree(item, ignore_errors=True)
                    else:
                        item.unlink(missing_ok=True)
            job.status, job.files = "failed", []
            job.error = state.get("error") if status == "failed" else INTERRUPTED
            job.analysis = None
            self._save(job)
        return job

    def _used_bytes(self) -> int:
        # Walk the folder before taking the lock so status polling never waits on it.
        return _folder_size(self.data_dir) if self.max_storage_bytes is not None else 0

    def _check_space(self, needed: int, used: int, message: str) -> None:
        """Reserve ``needed`` bytes, or refuse when the server is out of room.

        Call with ``self.lock`` held.
        """
        free = shutil.disk_usage(self.data_dir).free - self.reserved
        over_limit = (
            self.max_storage_bytes is not None
            and used + self.reserved + needed > self.max_storage_bytes
        )
        if over_limit or free - needed < DISK_RESERVE_BYTES:
            raise RequestError(message, HTTPStatus.INSUFFICIENT_STORAGE)
        self.reserved += needed

    def _check_queue(self) -> None:
        """Refuse new work while ``max_queue`` books are waiting. Hold ``self.lock``."""
        waiting = self.uploading + sum(job.status in ACTIVE_STATES for job in self.jobs.values())
        if waiting >= self.max_queue:
            raise RequestError(
                "The server is busy with other books. Try again in a few minutes.",
                HTTPStatus.SERVICE_UNAVAILABLE,
            )

    def upload(self, filename: str, stream, length: int) -> Job:
        """Save ``length`` bytes from ``stream`` as a new book, then analyse it."""
        name = Path(filename.replace("\\", "/")).name.strip()
        if not name or name.startswith("."):
            raise RequestError("The uploaded file needs a name.")
        suffix = Path(name).suffix.lower()
        if suffix not in SUPPORTED_EXTENSIONS:
            raise RequestError("Unsupported file type. Choose a PDF, TXT, DOCX, or EPUB book.")
        if suffix == ".pdf" and shutil.which("pdftotext") is None:
            raise RequestError("PDF books are not supported on this server.")
        if length <= 0:
            raise RequestError("The chosen file is empty.")

        job_id = uuid.uuid4().hex
        directory = self.data_dir / job_id
        used = self._used_bytes()
        with self.lock:
            self._check_queue()
            self._check_space(
                length, used, "The server is out of space for new books. Try again later."
            )
            self.uploading += 1

        job = None
        try:
            paths = ProjectPaths.from_project_dir(directory / "project")
            for folder in paths.required_directories():
                folder.mkdir(parents=True, exist_ok=True)
            source = paths.source_dir / name
            # Stream to disk so large uploads never sit in memory.
            remaining = length
            with source.open("wb") as handle:
                while remaining:
                    chunk = stream.read(min(UPLOAD_CHUNK, remaining))
                    if not chunk:
                        raise RequestError("The upload was interrupted. Try again.")
                    handle.write(chunk)
                    remaining -= len(chunk)
            job = Job(job_id, name, directory, paths, source)
        except BaseException:
            shutil.rmtree(directory, ignore_errors=True)
            raise
        finally:
            with self.lock:
                if job is not None:
                    self.jobs[job_id] = job
                self.uploading -= 1
                self.reserved -= length

        threading.Thread(
            target=self._analyse,
            args=(job,),
            name=f"{ANALYSIS_THREAD_PREFIX}-{job_id[:8]}",
            daemon=True,
        ).start()
        return job

    def _analyse(self, job: Job) -> None:
        with self.analysis_slots:
            token = TRACK_CANCEL.set(job.cancel)
            try:
                analysis = analyse_source(job.source, job.paths)
                result = asdict(analysis)
                status, error = "ready", None
            except Exception as exc:  # report every failure to the visitor
                result, status = None, "failed"
                error = f"The book could not be read. {exc}".strip()
            finally:
                TRACK_CANCEL.reset(token)
        with self.lock:
            cancelled = job.cancel.is_set()
            if not cancelled:
                job.analysis, job.status, job.error = result, status, error
                job.updated = time.time()
        if cancelled:
            self._finish_cancellation(job)
        else:
            self._save(job)

    # ----- step 2: start conversion -------------------------------------

    def start(self, job: Job, payload: Any) -> None:
        if not isinstance(payload, dict):
            raise RequestError("Send the conversion settings as a JSON object.")
        voice = payload.get("voice")
        if voice is None or voice == "":
            voice = self.voices[0]["id"]
        if not isinstance(voice, str) or voice not in self.voice_ids:
            raise RequestError("Choose one of the listed voices.")
        rate = _int_field(payload, "rate", DEFAULT_RATE)
        if not MIN_SPEECH_RATE <= rate <= MAX_SPEECH_RATE:
            raise RequestError(
                f"Speech rate must be between {MIN_SPEECH_RATE} and {MAX_SPEECH_RATE}."
            )
        bitrate = _int_field(payload, "bitrate", DEFAULT_BITRATE)
        if bitrate not in BITRATES:
            raise RequestError("Bitrate must be 128, 192, 256, or 320.")
        output = payload.get("output")
        if output is None or output == "":
            output = "both"
        if not isinstance(output, str) or output not in OUTPUT_FORMATS:
            raise RequestError("Output must be mp3, m4b, or both.")
        workers = _int_field(payload, "workers", self.max_workers)
        if not 1 <= workers <= self.max_workers:
            raise RequestError(f"Workers must be between 1 and {self.max_workers}.")

        with self.lock:
            if job.status != "ready" or job.analysis is None:
                raise RequestError("This book is not ready to convert.")
            front_count = len(job.analysis["front_sections"])
            words = int(job.analysis.get("words_total") or 0)

        used = self._used_bytes()
        keep = payload.get("front_matter", [])
        if not isinstance(keep, list) or not all(
            type(index) is int and 0 <= index < front_count for index in keep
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
            self._check_queue()
            needed = estimate_output_bytes(words, rate, bitrate, output)
            self._check_space(
                needed,
                used,
                "There is not enough space on the server for this audiobook right now. "
                "Try again later, or choose a lower bitrate or one output format.",
            )
            job.settings, job.options = settings, options
            job.reserved = needed
            job.status, job.updated = "queued", time.time()
        self._save(job)
        self.pending.put(job.id)

    def cancel(self, job: Job) -> None:
        """Stop a book at any stage before it finishes, and delete its files."""
        with self.lock:
            status = job.status
            if status in FINISHED_STATES:
                raise RequestError("This book has already finished.", HTTPStatus.CONFLICT)
            if status == "cancelling":
                return
            job.cancel.set()
            job.updated = time.time()
            job.status = "cancelling"
        if status not in {"analysing", "running"}:
            self._finish_cancellation(job)

    def _finish_cancellation(self, job: Job) -> None:
        shutil.rmtree(job.directory, ignore_errors=True)
        with self.lock:
            job.status, job.error = "cancelled", None
            job.files = []
            job.updated = time.time()
            self.reserved -= job.reserved
            job.reserved = 0
            if self.current is job:
                self.current = None

    def _work(self) -> None:
        while True:
            job_id = self.pending.get()
            with self.lock:
                job = self.jobs.get(job_id)
                if job is None or job.status != "queued":
                    continue  # cancelled while waiting
                job.status = "running"
                self.current = job
            token = TRACK_CANCEL.set(job.cancel)
            try:
                self._run(job)
                status, error = "done", None
            except Exception as exc:  # report every failure to the visitor
                status, error = "failed", str(exc) or exc.__class__.__name__
            finally:
                TRACK_CANCEL.reset(token)
            with self.lock:
                cancelled = job.cancel.is_set()
                if not cancelled:
                    job.status, job.error = status, error
                    job.updated = time.time()
                    self.current = None
                    self.reserved -= job.reserved
                    job.reserved = 0
            if cancelled:
                self._finish_cancellation(job)
            else:
                self._save(job)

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

        quiet = QUIET.set(True)
        try:
            audio = self._make_preview(voice, rate)
        finally:
            QUIET.reset(quiet)
        with self.lock:
            self.preview_cache[key] = audio
            while len(self.preview_cache) > 64:
                self.preview_cache.popitem(last=False)
        return audio

    def _make_preview(self, voice: str, rate: int) -> bytes:
        with self.preview_slots, tempfile.TemporaryDirectory(prefix="audiobook_preview_") as temp:
            temp_dir = Path(temp)
            text_file = temp_dir / "preview.txt"
            text_file.write_text(PREVIEW_TEXT, encoding="utf-8")
            mp3_file = temp_dir / "preview.mp3"
            settings = Settings(voice=voice, rate=rate, bitrate=128)
            create_audio_from_text(text_file, mp3_file, temp_dir, settings, PREVIEW_TEXT)
            return mp3_file.read_bytes()

    # ----- housekeeping and views ---------------------------------------

    def _clean(self) -> None:
        while True:
            time.sleep(600)
            self.remove_expired()

    def remove_expired(self, now: Optional[float] = None) -> None:
        now = now or time.time()
        unstarted = min(self.keep_seconds, UNSTARTED_SECONDS)
        with self.lock:
            expired = [
                job
                for job in self.jobs.values()
                if job.status not in ACTIVE_STATES
                and job.updated
                < now - (unstarted if job.status == "ready" else self.keep_seconds)
            ]
            for job in expired:
                del self.jobs[job.id]
        for job in expired:
            shutil.rmtree(job.directory, ignore_errors=True)

    def get(self, job_id: str) -> Optional[Job]:
        with self.lock:
            return self.jobs.get(job_id)

    def describe(self, job: Job, log_from: int = 0) -> dict:
        """The book's state, with the log lines numbered ``log_from`` and later."""
        with self.lock:
            log_start = max(log_from, job.log_total - len(job.log))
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
                "can_cancel": job.status in {"analysing", "ready", "queued", "running"},
                "progress": {"done": job.progress_done, "total": job.progress_total},
                "log": job.log[len(job.log) - (job.log_total - log_start):]
                if log_start < job.log_total
                else [],
                "log_start": log_start,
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
            "unstarted_hours": min(self.keep_seconds, UNSTARTED_SECONDS) / 3600,
        }


def make_handler(
    manager: JobManager, max_upload_bytes: int, allowed_hosts: Optional[set[str]] = None
):
    class Handler(BaseHTTPRequestHandler):
        server_version = f"AudiobookMaker/{VERSION}"
        protocol_version = "HTTP/1.1"
        # Close connections from visitors who stop sending, so they cannot hold threads.
        timeout = REQUEST_TIMEOUT

        def log_request(self, code="-", size="-") -> None:
            try:
                parts = urlparse(getattr(self, "path", "")).path.strip("/").split("/")
            except ValueError:
                return
            if len(parts) >= 3 and parts[:2] == ["api", "jobs"]:
                # The job ID grants access, and the filename may identify the book.
                if len(parts) == 5 and parts[3] == "files":
                    if isinstance(code, HTTPStatus):
                        code = code.value
                    self.log_message(
                        '"%s /api/jobs/[redacted]/files/[redacted]" %s %s',
                        self.command, code, size,
                    )
                return  # leave status polling out of the log
            super().log_request(code, size)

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

        def _body_length(self, limit: int) -> Optional[int]:
            """Return the declared body size, or send an error and return None."""
            try:
                length = int(self.headers.get("Content-Length", ""))
            except ValueError:
                length = -1
            if length < 0:
                self.close_connection = True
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
            return length

        def _read_body(self, limit: int) -> Optional[bytes]:
            length = self._body_length(limit)
            return None if length is None else self.rfile.read(length)

        # ----- routes ------------------------------------------------

        def _request_allowed(self) -> bool:
            """Refuse unknown host names and requests made by other websites."""
            host = host_name(self.headers.get("Host", ""))
            if allowed_hosts is not None and host not in allowed_hosts:
                self.close_connection = True
                self._error(
                    HTTPStatus.MISDIRECTED_REQUEST, "This server does not answer to that address."
                )
                return False
            # Following a link from elsewhere is fine; scripts and forms are not.
            if self.command in ("GET", "HEAD") and self.headers.get("Sec-Fetch-Mode") == "navigate":
                return True
            site = self.headers.get("Sec-Fetch-Site")
            if site is not None:
                foreign = site in ("cross-site", "same-site")
            else:
                origin = self.headers.get("Origin")
                own = {self.headers.get("Host", ""), self.headers.get("X-Forwarded-Host", "")}
                foreign = origin is not None and (
                    origin == "null" or urlparse(origin).netloc not in own - {""}
                )
            if foreign:
                self.close_connection = True
                self._error(HTTPStatus.FORBIDDEN, "Requests from other websites are not allowed.")
                return False
            return True

        def do_HEAD(self) -> None:
            self.do_GET()

        def do_GET(self) -> None:
            if not self._request_allowed():
                return
            url = urlparse(self.path)
            path = url.path
            if path in ("/", "/index.html"):
                self._send(HTTPStatus.OK, _static("index.html"), "text/html; charset=utf-8")
                return
            if path == "/guide" or path.startswith("/guide/"):
                page = render_page(path[len("/guide/"):].strip("/"), VERSION)
                if page is None:
                    self._error(HTTPStatus.NOT_FOUND, "There is no guide page at this address.")
                else:
                    self._send(HTTPStatus.OK, page, "text/html; charset=utf-8")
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
                    params = parse_qs(url.query)
                    try:
                        log_from = max(0, int(params.get("log_from", ["0"])[-1]))
                    except ValueError:
                        log_from = 0
                    self._json(HTTPStatus.OK, manager.describe(job, log_from))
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
            try:
                handle = file_path.open("rb")
                size = os.fstat(handle.fileno()).st_size
            except OSError:
                self._error(HTTPStatus.NOT_FOUND, "This book was not found or has expired.")
                return
            content_type = {
                ".m4b": "audio/mp4",
                ".zip": "application/zip",
                ".txt": "text/plain; charset=utf-8",
            }.get(file_path.suffix.lower(), "application/octet-stream")
            with handle:
                self._headers(
                    HTTPStatus.OK,
                    content_type,
                    size,
                    {
                        "Cache-Control": "no-store",
                        "Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}",
                    },
                )
                if self.command != "HEAD":
                    shutil.copyfileobj(handle, self.wfile, 1024 * 1024)

        def do_POST(self) -> None:
            if not self._request_allowed():
                return
            url = urlparse(self.path)
            parts = url.path.strip("/").split("/")
            if url.path == "/api/books":
                length = self._body_length(max_upload_bytes)
                if length is None:
                    return
                params = {key: values[-1] for key, values in parse_qs(url.query).items()}
                try:
                    job = manager.upload(params.get("filename", ""), self.rfile, length)
                except RequestError as error:
                    # The body may be unread, so the connection cannot be reused.
                    self.close_connection = True
                    self._error(error.status, str(error))
                    return
                self._json(HTTPStatus.CREATED, manager.describe(job))
                return
            if (
                len(parts) == 4
                and parts[:2] == ["api", "jobs"]
                and JOB_ID_PATTERN.match(parts[2])
                and parts[3] == "cancel"
            ):
                if self._read_body(MAX_JSON_BYTES) is None:
                    return
                job = self._job_from(parts)
                if job is None:
                    return
                try:
                    manager.cancel(job)
                except RequestError as error:
                    self._error(error.status, str(error))
                    return
                self._json(HTTPStatus.OK, manager.describe(job))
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
                    payload = json.loads(body or b"{}")
                except (ValueError, RecursionError):
                    self._error(HTTPStatus.BAD_REQUEST, "The settings were not valid JSON.")
                    return
                try:
                    manager.start(job, payload)
                except RequestError as error:
                    self._error(error.status, str(error))
                    return
                self._json(HTTPStatus.ACCEPTED, manager.describe(job))
                return
            self._error(HTTPStatus.NOT_FOUND, "Not found.")

    return Handler


def _positive_int(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be 1 or more")
    return number


def _non_negative(value: str) -> float:
    number = float(value)
    if number < 0:
        raise argparse.ArgumentTypeError("must be 0 or more")
    return number


# name: (type, default, help). Every option can be saved with --save.
OPTIONS = {
    "host": (
        str,
        "127.0.0.1",
        "Address to listen on (default 127.0.0.1, this computer only). "
        "Use 0.0.0.0 to accept visitors from other computers.",
    ),
    "port": (None, 8000, "Port to listen on (default 8000; 0 picks a free one)."),
    "data_dir": (
        Path,
        None,
        "Folder for uploads and finished audiobooks (default: ~/Library/Application "
        "Support/Audiobook Maker/Web on a Mac, ~/.local/share/audiobook-maker/web on Linux).",
    ),
    "max_upload_mb": (_positive_int, 100, "Largest accepted upload in MB (default 100)."),
    "keep_hours": (
        _non_negative,
        24,
        "Delete finished audiobooks this many hours after their last activity (default 24).",
    ),
    "max_workers": (
        _positive_int,
        None,
        "Most tracks one conversion may process at once (default: number of CPU cores).",
    ),
    "max_storage_gb": (
        _non_negative,
        10,
        "Most disk space for uploads and audiobooks, in GB (default 10; 0 for no limit).",
    ),
    "max_queue": (
        _positive_int,
        10,
        "Most books being read, waiting or converting at once (default 10).",
    ),
    "allowed_hosts": (
        str,
        [],
        "Also answer to this host name, such as books.example.com. Repeat for more names.",
    ),
}


class OptionsError(ValueError):
    """A saved web setting is not valid."""


def parse_args(argv=None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=f"Audiobook Maker {VERSION} web server.",
        epilog=f"Options given here override saved ones. Saved options: {web_settings_path()}",
    )
    for name, (kind, _default, text) in OPTIONS.items():
        flag = "--allowed-host" if name == "allowed_hosts" else "--" + name.replace("_", "-")
        extra = {"action": "append"} if name == "allowed_hosts" else {}
        parser.add_argument(
            flag, dest=name, type=_port if name == "port" else kind, help=text, **extra
        )
    parser.add_argument(
        "--save",
        action="store_true",
        help="Save the options given with --save for future starts, then exit. "
        "Restart the server or service to use them.",
    )
    return parser.parse_args(argv)


def load_saved_options() -> dict:
    """Options saved with --save, checked the same way as on the command line."""
    path = web_settings_path()
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as error:
        raise OptionsError(f"Could not read {path}. {error}") from error
    if not isinstance(saved, dict):
        raise OptionsError(f"{path} must hold a JSON object.")
    options = {}
    for name, value in saved.items():
        if name not in OPTIONS:
            raise OptionsError(f"{path}: {name} is not a web setting.")
        kind = _port if name == "port" else OPTIONS[name][0]
        try:
            if name == "allowed_hosts":
                if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
                    raise ValueError("must be a list of host names")
                options[name] = value
            else:
                options[name] = kind(str(value))
        except (argparse.ArgumentTypeError, TypeError, ValueError) as error:
            raise OptionsError(f"{path}: {name} {error}.") from error
    return options


def resolve_options(args: argparse.Namespace, saved: dict) -> dict:
    """Command line first, then saved options, then defaults."""
    resolved = {}
    for name, (_kind, default, _text) in OPTIONS.items():
        given = getattr(args, name)
        resolved[name] = given if given is not None else saved.get(name, default)
    return resolved


def save_options(args: argparse.Namespace, saved: dict) -> Path:
    # A service starts in another folder, so save the data folder as a full path.
    updates = {
        name: str(value.expanduser().resolve()) if isinstance(value, Path) else value
        for name in OPTIONS
        if (value := getattr(args, name)) is not None
    }
    path = web_settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    merged = {**{k: str(v) if isinstance(v, Path) else v for k, v in saved.items()}, **updates}
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(json.dumps(merged, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, path)
    return path


def _port(value: str) -> int:
    try:
        port = int(value)
    except ValueError:
        port = -1
    if not 0 <= port <= 65535:
        raise argparse.ArgumentTypeError("must be a whole number from 0 to 65535")
    return port


def main(argv=None) -> int:
    args = parse_args(argv)
    try:
        saved = load_saved_options()
    except OptionsError as error:
        print(f"{error} Fix or delete the file, then try again.", file=sys.stderr, flush=True)
        return 2
    if args.save:
        if not any(getattr(args, name) is not None for name in OPTIONS):
            print("Give the options to save, such as --port 8080 --save.", file=sys.stderr)
            return 2
        path = save_options(args, saved)
        print(f"Saved web settings to {path}. Restart the web server to use them.", flush=True)
        return 0
    options = argparse.Namespace(**resolve_options(args, saved))

    for tool in ("ffmpeg", "ffprobe"):
        check_tool(tool)
    check_speech_engine()

    data_dir = (options.data_dir or web_data_dir()).expanduser()
    data_dir.mkdir(parents=True, exist_ok=True)
    args = options

    voices = [{"id": identifier, "name": label} for identifier, label in list_voices()]
    manager = JobManager(
        data_dir,
        voices,
        args.keep_hours,
        args.max_workers,
        max_storage_bytes=int(args.max_storage_gb * 1024**3),
        max_queue=args.max_queue,
    )
    try:
        server = ThreadingHTTPServer(
            (args.host, args.port),
            make_handler(
                manager,
                args.max_upload_mb * 1024 * 1024,
                allowed_host_names(args.host, args.allowed_hosts),
            ),
        )
    except OSError as error:
        if error.errno == errno.EADDRINUSE:
            message = f"Port {args.port} is already in use. Choose another with --port."
        elif error.errno == errno.EACCES:
            message = f"Port {args.port} needs administrator rights. Choose one above 1023."
        else:
            message = f"Could not listen on {args.host}:{args.port}. {error.strerror or error}"
        print(message, file=sys.stderr, flush=True)
        return 1
    server.daemon_threads = True
    shown_host = "localhost" if args.host in ("127.0.0.1", "0.0.0.0", "") else args.host
    print(f"Audiobook Maker {VERSION} web server", flush=True)
    voice_count = f"{len(voices)} {'voice' if len(voices) == 1 else 'voices'}"
    print(f"Speech engine: {speech_engine_name()} ({voice_count})", flush=True)
    print(f"Data folder: {data_dir}", flush=True)
    if manager.jobs:
        count = len(manager.jobs)
        print(f"Kept {count} {'book' if count == 1 else 'books'} from an earlier run.", flush=True)
    if manager.removed_on_start:
        count = manager.removed_on_start
        books = "book" if count == 1 else "books"
        print(f"Removed {count} {books} left from an earlier run.", flush=True)
    print(f"Open http://{shown_host}:{server.server_address[1]}/ in a browser.", flush=True)
    if args.host not in LOOPBACK_HOSTS:
        print(
            "Anyone who can reach this address can use the server. For a password "
            "and HTTPS, run it behind Caddy; see Share the web interface in the README.",
            flush=True,
        )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping.", flush=True)
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
