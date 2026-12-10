"""Read untrusted web uploads outside the server process.

Upload size is a transport limit. A compressed document can expand well beyond
it, and a parser can spend excessive CPU or produce excessive output. Limit
archive sizes before document parsing, and bound the subprocess's resources,
lifetime and JSON reply. Both review and conversion use this path.
"""

import base64
import json
import os
import resource
import signal
import subprocess
import sys
import tempfile
import time
import zipfile
from dataclasses import asdict
from pathlib import Path

from . import pipeline
from .common import (
    TRACK_CANCEL,
    ConversionOptions,
    ExtractedSource,
    ProjectPaths,
    Section,
    Settings,
)

MAX_ARCHIVE_ENTRIES = 10_000
MAX_ARCHIVE_MEMBER_BYTES = 32 * 1024**2
MAX_ARCHIVE_BYTES = 128 * 1024**2
MAX_RESULT_BYTES = 32 * 1024**2
MAX_MEMORY_BYTES = 1024**3
CPU_SECONDS = 30
WALL_SECONDS = 45
LIMIT_MESSAGE = "The book is too large or complex to read. Try a smaller copy."


def _check_archive(source: Path) -> None:
    with zipfile.ZipFile(source) as archive:
        entries = archive.infolist()
        if (
            len(entries) > MAX_ARCHIVE_ENTRIES
            or any(entry.file_size > MAX_ARCHIVE_MEMBER_BYTES for entry in entries)
            or sum(entry.file_size for entry in entries) > MAX_ARCHIVE_BYTES
        ):
            raise ValueError(LIMIT_MESSAGE)


def _set_limit(key: int, maximum: int) -> None:
    soft, hard = resource.getrlimit(key)
    limit = min(value for value in (soft, hard, maximum) if value != resource.RLIM_INFINITY)
    resource.setrlimit(key, (limit, limit))


def _child(mode: str, source: Path, project: Path, result: Path) -> None:
    if sys.platform.startswith("linux"):
        _set_limit(resource.RLIMIT_AS, MAX_MEMORY_BYTES)
    _set_limit(resource.RLIMIT_CORE, 0)
    _set_limit(resource.RLIMIT_CPU, CPU_SECONDS)
    _set_limit(resource.RLIMIT_FSIZE, MAX_RESULT_BYTES)
    try:
        if source.suffix.lower() in {".epub", ".docx"}:
            _check_archive(source)
        contents = pipeline.read_book(source, ProjectPaths.from_project_dir(project))
        if mode == "summary":
            data = asdict(pipeline.summarise_book(contents))
        else:
            data = asdict(contents)
            cover = contents.extracted.cover_art
            if cover:
                mime, image = cover
                data["extracted"]["cover_art"] = [mime, base64.b64encode(image).decode("ascii")]
        reply = {"book": data}
    except (MemoryError, RecursionError):
        reply = {"error": LIMIT_MESSAGE}
    except (ValueError, RuntimeError, zipfile.BadZipFile) as error:
        reply = {"error": str(error)[:500]}
    with result.open("w", encoding="utf-8") as output:
        json.dump(reply, output, ensure_ascii=False)


def _group_memory(group: int) -> int:
    # macOS does not enforce a small address-space limit. Monitor resident memory
    # for the reader and helpers such as pdftotext.
    rows = subprocess.check_output(
        ["/bin/ps", "-axo", "pgid=,rss="], text=True, timeout=1,
    )
    return sum(
        int(rss) * 1024 for pid, rss in (row.split() for row in rows.splitlines())
        if int(pid) == group
    )


def _stop_group(process: subprocess.Popen) -> None:
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    process.wait()


def _read_book(source: Path, paths: ProjectPaths, mode: str) -> dict:
    cancel = TRACK_CANCEL.get()
    if cancel is not None and cancel.is_set():
        raise InterruptedError("Book reading cancelled.")
    with tempfile.TemporaryDirectory(prefix="audiobook_input_") as directory:
        result = Path(directory) / "result.json"
        with subprocess.Popen(
            [sys.executable, "-m", __name__, mode, str(source.resolve()),
             str(paths.project_dir.resolve()), str(result)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        ) as process:
            deadline = time.monotonic() + WALL_SECONDS
            try:
                while True:
                    if cancel is not None and cancel.is_set():
                        raise InterruptedError("Book reading cancelled.")
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise ValueError(LIMIT_MESSAGE)
                    try:
                        status = process.wait(timeout=min(remaining, 0.2))
                        break
                    except subprocess.TimeoutExpired:
                        if sys.platform == "darwin" and _group_memory(process.pid) > MAX_MEMORY_BYTES:
                            raise ValueError(LIMIT_MESSAGE)
                if status != 0:
                    raise ValueError(LIMIT_MESSAGE)
            except BaseException:
                _stop_group(process)
                raise
        with result.open("rb") as reply:
            raw = reply.read(MAX_RESULT_BYTES + 1)
        if len(raw) > MAX_RESULT_BYTES:
            raise ValueError(LIMIT_MESSAGE)
        payload = json.loads(raw)
        if "error" in payload:
            raise ValueError(payload["error"])
        return payload["book"]


def analyse_source(source: Path, paths: ProjectPaths) -> pipeline.BookAnalysis:
    book = _read_book(source, paths, "summary")
    book["front_sections"] = [
        pipeline.FrontSectionSummary(**section) for section in book["front_sections"]
    ]
    return pipeline.BookAnalysis(**book)


def process_source(
    source: Path,
    settings: Settings,
    authors: list[str],
    force: bool,
    paths: ProjectPaths,
    options: ConversionOptions,
) -> pipeline.ConversionOutcome:
    book = _read_book(source, paths, "contents")
    extracted = book["extracted"]
    if extracted["cover_art"]:
        mime, encoded = extracted["cover_art"]
        extracted["cover_art"] = (mime, base64.b64decode(encoded, validate=True))
    book["extracted"] = ExtractedSource(**extracted)
    for key in ("front_sections", "main_sections"):
        book[key] = [Section(**section) for section in book[key]]
    return pipeline.process_source(
        source, settings, authors, force, paths, options, contents=pipeline.BookContents(**book),
    )


if __name__ == "__main__":
    _mode, _source, _project, _result = sys.argv[1:]
    _child(_mode, Path(_source), Path(_project), Path(_result))
