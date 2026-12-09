import os
import shutil
import tempfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextvars import copy_context
from dataclasses import dataclass, replace
from datetime import datetime
from enum import Enum, auto
from pathlib import Path
from threading import Event
from time import monotonic
from typing import Any, Optional

from .audio import (
    create_audio_from_text,
    estimate_duration_seconds,
    format_duration,
    get_audio_duration,
    prepare_speech_voice,
    tag_mp3,
)
from .chapters import (
    build_track_plan,
    clean_section_heading_title,
    clean_spoken_section_text,
    review_front_matter,
    split_book_text,
)
from .common import (
    TRACK_CANCEL,
    VERSION,
    ConversionOptions,
    ProjectPaths,
    Settings,
    say,
)
from .extractors import extract_source_text
from .files import unique_filename, write_report
from .m4b import M4BChapter, create_m4b
from .notifications import Speech
from .settings import GoBack, choose_author, choose_title, confirm, output_format_description
from .text_utils import (
    clean_heading_for_filename,
    pretty_title_from_filename,
    safe_filename,
    suggest_title_author,
    word_count,
)


class ConversionOutcome(Enum):
    COMPLETED = auto()

    CANCELLED = auto()

    FAILED = auto()


def _write_cover_art_to_temp(
    cover_art: Optional[tuple[str, bytes]],
    temp_dir: Path,
) -> Optional[Path]:

    if not cover_art:
        return None

    mime, data = cover_art

    suffixes = {
        "image/jpeg": ".jpg",
        "image/jpg": ".jpg",
        "image/png": ".png",
        "image/webp": ".webp",
    }

    cover_path = temp_dir / f"cover{suffixes.get(mime.lower(), '.jpg')}"

    cover_path.write_bytes(data)

    return cover_path


def _publish_outputs(outputs: list[tuple[Path, Path]]) -> None:
    # A backup belongs beside its final destination, on the same filesystem.
    # Keep it on disk if rollback itself fails.
    backups: dict[Path, Path] = {}
    committed: list[tuple[Path, Path]] = []
    try:
        for staged, destination in outputs:
            if destination.exists() or destination.is_symlink():
                backup_root = Path(tempfile.mkdtemp(
                    prefix=f".{destination.name}.backup-", dir=destination.parent
                ))
                backup = backup_root / destination.name
                backups[destination] = backup
                os.replace(destination, backup)
            committed.append((staged, destination))
            os.replace(staged, destination)
    except BaseException:
        for staged, destination in reversed(committed):
            if not staged.exists():
                os.replace(destination, staged)
        for destination, backup in backups.items():
            if backup.exists() or backup.is_symlink():
                os.replace(backup, destination)
            backup.parent.rmdir()
        raise
    for backup in backups.values():
        shutil.rmtree(backup.parent, ignore_errors=True)


def _output_directories(
    book_finished_dir: Path,
    output_format: str,
) -> tuple[Optional[Path], Optional[Path]]:

    if output_format == "mp3":
        return book_finished_dir, None

    if output_format == "m4b":
        return None, book_finished_dir

    if output_format == "both":
        return book_finished_dir / "MP3", book_finished_dir

    raise ValueError(f"Unsupported output format: {output_format}")


@dataclass
class PreparedBook:
    source_path: Path
    extracted: Any
    source_type: str
    title: str
    author: str
    book_title: str
    text: str
    words_total: int
    warnings: list[str]
    front_sections: list[Any]
    main_sections: list[Any]
    main_start: str


@dataclass
class TrackPlan:
    tracks: list[Any]
    kept_front: list[Any]
    kept_words: int


@dataclass
class OutputPlan:
    output_format: str
    book_finished_dir: Path
    chapter_text_dir: Path
    mp3_output_dir: Optional[Path]
    m4b_output_dir: Optional[Path]
    report_path: Path


@dataclass
class ConversionResult:
    actual_seconds: float
    m4b_result: Any


@dataclass(frozen=True)
class PreparedTrack:
    display_number: str
    track_number: int
    base_heading: str
    text_file: Path
    mp3_file: Path
    existing_mp3_file: Optional[Path]
    spoken_text: str
    word_total: int


@dataclass(frozen=True)
class TrackConversionResult:
    chapter: M4BChapter
    duration: float
    report_lines: tuple[str, ...]


def _analyse_extracted_book(
    source_path: Path,
    settings: Settings,
    paths: ProjectPaths,
) -> tuple[Any, str, str, str, int, list[str], list[Any], list[Any], str]:
    raw_guess_title = pretty_title_from_filename(source_path)
    safe_guess = safe_filename(raw_guess_title)
    extracted = extract_source_text(
        source_path,
        safe_guess,
        paths.extracted_text_dir,
    )
    text = extracted.text
    words_total = word_count(text)
    warnings: list[str] = []

    if len(text) < 500 or words_total < 100:
        warnings.append(
            "Extracted text is very short. This source may be scanned, empty, or badly extracted."
        )

    front_sections, main_sections, main_start = split_book_text(text)

    if len(main_sections) == 1:
        warnings.append("Only 1 main section found. Chapter detection may have failed.")

    if len(main_sections) > 150:
        warnings.append("Very high section count. Chapter detection may be too aggressive.")

    guessed_title, guessed_author = suggest_title_author(source_path, text)
    suggested_title = extracted.metadata_title or guessed_title
    suggested_author = extracted.metadata_author or guessed_author

    return (
        extracted,
        safe_guess,
        suggested_title,
        suggested_author,
        words_total,
        warnings,
        front_sections,
        main_sections,
        main_start,
    )


def _choose_book_identity(
    source_path: Path,
    suggested_title: str,
    suggested_author: Optional[str],
    run_authors: list[str],
    options: ConversionOptions,
) -> tuple[str, str]:
    if options.non_interactive:
        return (
            options.title or suggested_title,
            options.author or suggested_author or "Unknown Author",
        )

    title = choose_title(source_path, suggested_title)
    author = choose_author(
        source_path,
        suggested_author,
        run_authors,
    )
    return title, author


def _prepare_book(
    source_path: Path,
    settings: Settings,
    run_authors: list[str],
    paths: ProjectPaths,
    options: ConversionOptions,
) -> PreparedBook:
    (
        extracted,
        safe_guess,
        suggested_title,
        suggested_author,
        words_total,
        warnings,
        front_sections,
        main_sections,
        main_start,
    ) = _analyse_extracted_book(source_path, settings, paths)

    title, author = _choose_book_identity(
        source_path,
        suggested_title,
        suggested_author,
        run_authors,
        options,
    )
    book_title = safe_filename(title)

    if book_title != safe_guess:
        (paths.extracted_text_dir / f"{book_title}.txt").write_text(
            extracted.text,
            encoding="utf-8",
        )

    return PreparedBook(
        source_path=source_path,
        extracted=extracted,
        source_type=extracted.source_type,
        title=title,
        author=author,
        book_title=book_title,
        text=extracted.text,
        words_total=words_total,
        warnings=warnings,
        front_sections=front_sections,
        main_sections=main_sections,
        main_start=main_start,
    )


def _announce_book_analysis(book: PreparedBook, settings: Settings) -> None:
    if settings.verbosity != "quiet":
        say(f"Extracted {book.words_total} words from {book.source_type}.")
    if settings.verbosity == "detailed":
        say(f"Main book starts at {book.main_start}. Found {len(book.main_sections)} main sections.")
        for detail in book.extracted.details:
            say(detail)

    for warning in book.warnings:
        say(f"Warning: {warning}")


def _review_track_plan(
    book: PreparedBook,
    settings: Settings,
    options: ConversionOptions,
) -> Optional[TrackPlan]:
    while True:
        if options.non_interactive:
            kept_front = book.front_sections if options.front_matter == "keep" else []
        else:
            kept_front = review_front_matter(book.front_sections)

        tracks = build_track_plan(book.title, book.author, kept_front, book.main_sections)
        kept_words = sum(word_count(section.text) for section in tracks)
        spoken_length = format_duration(estimate_duration_seconds(kept_words, settings.rate))
        summary = f"Create {len(tracks)} tracks with about {spoken_length} of audio?"
        if settings.verbosity == "detailed":
            say(f"Voice: {settings.voice}. Rate: {settings.rate} words per minute. Bitrate: {settings.bitrate} kbps.")
            say(f"Words to narrate: {kept_words}.")
        try:
            if options.non_interactive or confirm(summary, default=True):
                return TrackPlan(tracks=tracks, kept_front=kept_front, kept_words=kept_words)
        except GoBack:
            if book.front_sections:
                continue
            raise
        say(f"Skipped: {book.title}")
        return None


def _prepare_output_plan(
    book: PreparedBook,
    settings: Settings,
    paths: ProjectPaths,
) -> OutputPlan:
    output_format = settings.output_format or "mp3"
    book_finished_dir = paths.finished_dir / book.book_title
    chapter_text_dir = paths.chapter_text_dir / book.book_title
    mp3_output_dir, m4b_output_dir = _output_directories(
        book_finished_dir,
        output_format,
    )

    book_finished_dir.mkdir(parents=True, exist_ok=True)

    if mp3_output_dir is not None:
        mp3_output_dir.mkdir(parents=True, exist_ok=True)

    chapter_text_dir.mkdir(parents=True, exist_ok=True)
    paths.reports_dir.mkdir(parents=True, exist_ok=True)

    return OutputPlan(
        output_format=output_format,
        book_finished_dir=book_finished_dir,
        chapter_text_dir=chapter_text_dir,
        mp3_output_dir=mp3_output_dir,
        m4b_output_dir=m4b_output_dir,
        report_path=paths.reports_dir / f"{book.book_title} report.txt",
    )


def _initial_conversion_report(
    book: PreparedBook,
    track_plan: TrackPlan,
    output_plan: OutputPlan,
    settings: Settings,
) -> list[str]:
    report = [
        f"Report for: {book.title}",
        f"Script version: {VERSION}",
        f"Source file: {book.source_path}",
        f"Source type: {book.source_type}",
        f"Author: {book.author}",
        f"Voice: {settings.voice}",
        f"Rate: {settings.rate} words per minute",
        f"Output format: {output_format_description(output_plan.output_format)}",
        f"MP3 bitrate setting: {settings.bitrate} kbps",
        f"Total extracted words: {book.words_total}",
        f"Words to speak: {track_plan.kept_words}",
        (
            "Estimated spoken length: "
            f"{format_duration(estimate_duration_seconds(track_plan.kept_words, settings.rate))}"
        ),
        f"Started: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        "",
        f"Front matter found: {len(book.front_sections)}",
        f"Front matter kept: {len(track_plan.kept_front)}",
        f"Main sections found: {len(book.main_sections)}",
        f"Tracks planned: {len(track_plan.tracks)}",
        f"Cover art available: {'yes' if book.extracted.cover_art else 'no'}",
        "",
    ]

    if book.extracted.details:
        report.append("Source extraction details:")
        report.extend(f"- {detail}" for detail in book.extracted.details)
        report.append("")

    if book.warnings:
        report.append("Warnings:")
        report.extend(f"- {warning}" for warning in book.warnings)
        report.append("")

    return report


def _track_output_details(
    index: int,
    tracks: list[Any],
    title: str,
) -> tuple[str, int, str]:
    section = tracks[index - 1]

    if section.kind == "intro":
        return "000", 1, title

    number = index - 1 if tracks and tracks[0].kind == "intro" else index
    return (
        str(number).zfill(3),
        index,
        clean_section_heading_title(section.heading),
    )


def _prepare_track(
    *,
    index: int,
    tracks: list[Any],
    book: PreparedBook,
    output_plan: OutputPlan,
    temp_dir: Path,
    mp3_staging_dir: Optional[Path],
    used_names: set[str],
) -> PreparedTrack:
    section = tracks[index - 1]
    display_number, track_number, base_heading = _track_output_details(
        index,
        tracks,
        book.title,
    )
    clean_heading = unique_filename(
        clean_heading_for_filename(base_heading),
        used_names,
    )
    text_filename = f"{book.book_title} - {display_number} - {clean_heading}.txt"
    mp3_filename = f"{book.book_title} - {display_number} - {clean_heading}.mp3"
    text_file = output_plan.chapter_text_dir / text_filename

    if output_plan.mp3_output_dir is None:
        mp3_file = temp_dir / mp3_filename
        existing_mp3_file = None
    else:
        if mp3_staging_dir is None:
            raise RuntimeError("MP3 staging directory was not prepared.")

        existing_mp3_file = output_plan.mp3_output_dir / mp3_filename
        mp3_file = mp3_staging_dir / mp3_filename

    spoken_text = clean_spoken_section_text(
        section.text,
        base_heading,
    )
    text_file.write_text(spoken_text, encoding="utf-8")

    return PreparedTrack(
        display_number=display_number,
        track_number=track_number,
        base_heading=base_heading,
        text_file=text_file,
        mp3_file=mp3_file,
        existing_mp3_file=existing_mp3_file,
        spoken_text=spoken_text,
        word_total=word_count(spoken_text),
    )


def _convert_prepared_track(
    track: PreparedTrack,
    *,
    book: PreparedBook,
    settings: Settings,
    force: bool,
    temp_dir: Path,
    total_tracks: int,
) -> TrackConversionResult:
    can_skip_existing = (
        track.existing_mp3_file is not None and track.existing_mp3_file.exists() and not force
    )
    report_lines: list[str] = []

    if can_skip_existing:
        if settings.verbosity == "detailed":
            say(
                f"Reusing {track.display_number} of "
                f"{str(total_tracks).zfill(3)}: {track.base_heading}."
            )
        shutil.copy2(track.existing_mp3_file, track.mp3_file)
        report_lines.append(f"Skipped existing: {track.mp3_file.name}")
    else:
        if settings.verbosity == "detailed":
            say(
                f"Creating {track.display_number} of "
                f"{str(total_tracks).zfill(3)}: {track.base_heading}, {track.word_total} words."
            )
        create_audio_from_text(
            track.text_file,
            track.mp3_file,
            temp_dir,
            settings,
            track.spoken_text,
        )

        if track.existing_mp3_file is not None:
            report_lines.append(f"Created: {track.mp3_file.name}")

    if track.existing_mp3_file is not None:
        tag_mp3(
            track.mp3_file,
            book.title,
            book.author,
            track.base_heading,
            track.track_number,
            total_tracks,
            settings,
            book.extracted.cover_art,
        )

    duration = get_audio_duration(track.mp3_file)

    report_lines.append(f"Verified: {track.base_heading} — {format_duration(duration)}")
    if settings.verbosity == "detailed":
        say(f"Verified {track.base_heading}: {format_duration(duration)}.")

    return TrackConversionResult(
        chapter=M4BChapter(
            title=track.base_heading,
            audio_path=track.mp3_file,
            duration_seconds=duration,
        ),
        duration=duration,
        report_lines=tuple(report_lines),
    )


def _conversion_worker_count(requested_jobs: Optional[int], track_count: int) -> int:
    if track_count < 1:
        return 1
    if requested_jobs is not None and requested_jobs < 1:
        raise ValueError("Worker count must be at least 1.")
    available = requested_jobs if requested_jobs is not None else (os.cpu_count() or 1)
    return min(available, track_count)


def _convert_tracks(
    tracks: list[PreparedTrack],
    *,
    book: PreparedBook,
    settings: Settings,
    force: bool,
    temp_dir: Path,
    jobs: Optional[int],
) -> list[TrackConversionResult]:
    worker_count = _conversion_worker_count(jobs, len(tracks))
    if settings.verbosity == "detailed":
        say(f"Track processing workers: {worker_count}.")
    if settings.verbosity != "quiet":
        say("Creating and verifying audio tracks.")
    prepare_speech_voice(settings.voice)

    indexed_tracks = list(enumerate(tracks))
    if worker_count > 1:
        indexed_tracks.sort(key=lambda item: (-item[1].word_total, item[0]))

    with Speech() as speech:
        progress = TrackProgress(tracks, force, settings, speech)
        if worker_count == 1:
            results = []
            for track in tracks:
                results.append(_convert_prepared_track(
                    track, book=book, settings=settings, force=force, temp_dir=temp_dir,
                    total_tracks=len(tracks),
                ))
                progress.completed(track)
            return results

        with ThreadPoolExecutor(
            max_workers=worker_count,
            thread_name_prefix="audiobook-track",
        ) as executor:
            cancelled = Event()
            futures = {}
            results_by_index = {}
            try:
                for index, track in indexed_tracks:
                    context = copy_context()
                    context.run(TRACK_CANCEL.set, cancelled)
                    future = executor.submit(
                        context.run, _convert_prepared_track, track,
                        book=book, settings=settings, force=force, temp_dir=temp_dir,
                        total_tracks=len(tracks),
                    )
                    futures[future] = index
                for future in as_completed(futures):
                    index = futures[future]
                    results_by_index[index] = future.result()
                    progress.completed(tracks[index])
            except BaseException:
                cancelled.set()
                speech.stop()
                for future in futures:
                    future.cancel()
                raise

    return [results_by_index[index] for index in range(len(tracks))]


class TrackProgress:
    def __init__(self, tracks: list[PreparedTrack], force: bool, settings: Settings, speech: Speech):
        self.settings = settings
        self.speech = speech
        self.weights = {
            track.track_number: (
                1 if not force and track.existing_mp3_file and track.existing_mp3_file.exists()
                else max(1, track.word_total)
            )
            for track in tracks
        }
        self.total = sum(self.weights.values())
        self.finished = 0
        self.count = 0
        self.started = monotonic()
        self.last_output = self.started
        self.last_speech = self.started
        self.last_percent = 0

    def completed(self, track: PreparedTrack) -> None:
        self.finished += self.weights[track.track_number]
        self.count += 1
        percent = int(100 * self.finished / self.total)
        now = monotonic()
        elapsed = now - self.started
        if percent < 100 and (percent < self.last_percent + 10 or now - self.last_output < 5):
            return
        self.last_output = now
        self.last_percent = percent
        message = f"Audio tracks {percent}% complete. Elapsed {format_duration(elapsed)}."
        if percent < 100 and elapsed >= 10 and self.count >= 2:
            remaining = elapsed * (self.total - self.finished) / self.finished
            message += f" About {format_duration(remaining)} remaining for tracks."
        if self.settings.verbosity != "quiet":
            say(message)
        if self.settings.spoken_progress and now - self.last_speech >= 30 and percent < 100:
            self.speech.start(message)
            self.last_speech = now


def _create_m4b_output(
    *,
    book: PreparedBook,
    output_path: Path,
    settings: Settings,
    chapters: list[M4BChapter],
    temp_dir: Path,
    report: list[str],
) -> Any:
    if settings.verbosity != "quiet":
        say("Creating and verifying the chapterised M4B.")

    cover_path = _write_cover_art_to_temp(
        book.extracted.cover_art,
        temp_dir,
    )

    m4b_result = create_m4b(
        chapters=chapters,
        output_path=output_path,
        title=book.title,
        author=book.author,
        narrator=f"macOS {settings.voice}",
        cover_path=cover_path,
        bitrate_kbps=settings.bitrate,
        extra_metadata={
            "date": str(datetime.now().year),
            "encoder": f"Audiobook Maker {VERSION}",
        },
    )

    report.append("")
    report.append(f"M4B created: {m4b_result.output_path.name}")
    report.append(f"M4B chapters: {m4b_result.chapter_count}")
    report.append(f"M4B duration: {format_duration(m4b_result.duration_seconds)}")
    report.append(f"M4B cover art embedded: {'yes' if m4b_result.has_cover_art else 'no'}")

    return m4b_result


def _run_conversion(
    *,
    book: PreparedBook,
    track_plan: TrackPlan,
    output_plan: OutputPlan,
    settings: Settings,
    force: bool,
    report: list[str],
    jobs: Optional[int] = None,
) -> ConversionResult:
    actual_seconds = 0.0
    used_names: set[str] = set()

    with (
        tempfile.TemporaryDirectory(prefix="audiobook_maker_") as temp,
        tempfile.TemporaryDirectory(
            prefix=".audiobook-staging-", dir=output_plan.book_finished_dir.parent
        ) as staging,
    ):
        temp_dir = Path(temp)
        staging_dir = Path(staging)
        mp3_staging_dir = None
        if output_plan.mp3_output_dir is not None:
            mp3_staging_dir = staging_dir / "MP3"
            mp3_staging_dir.mkdir()
        prepared_tracks = [
            _prepare_track(
                index=index,
                tracks=track_plan.tracks,
                book=book,
                output_plan=output_plan,
                temp_dir=temp_dir,
                mp3_staging_dir=mp3_staging_dir,
                used_names=used_names,
            )
            for index in range(1, len(track_plan.tracks) + 1)
        ]
        native_speech_api = prepare_speech_voice(settings.voice)
        worker_count = _conversion_worker_count(jobs, len(prepared_tracks))
        report.append(
            "Speech synthesis engine: "
            + ("native macOS API" if native_speech_api else "say command")
        )
        report.append("MP3 encoding engine: FFmpeg command")
        report.append(f"Track processing workers: {worker_count}")
        results = _convert_tracks(
            prepared_tracks,
            book=book,
            settings=settings,
            force=force,
            temp_dir=temp_dir,
            jobs=jobs,
        )
        m4b_chapters = [result.chapter for result in results]

        for result in results:
            actual_seconds += result.duration
            report.extend(result.report_lines)

        outputs = []
        if mp3_staging_dir is not None:
            outputs.append((mp3_staging_dir, output_plan.mp3_output_dir))
        m4b_result = None
        if output_plan.m4b_output_dir is not None:
            staged_m4b = staging_dir / f"{book.book_title}.m4b"
            m4b_result = _create_m4b_output(
                book=book,
                output_path=staged_m4b,
                settings=settings,
                chapters=m4b_chapters,
                temp_dir=temp_dir,
                report=report,
            )
            final_m4b = output_plan.m4b_output_dir / staged_m4b.name
            outputs.append((staged_m4b, final_m4b))
            m4b_result = replace(m4b_result, output_path=final_m4b)
        _publish_outputs(outputs)

    return ConversionResult(
        actual_seconds=actual_seconds,
        m4b_result=m4b_result,
    )


def _finish_conversion(
    *,
    book: PreparedBook,
    output_plan: OutputPlan,
    result: ConversionResult,
    report: list[str],
    settings: Settings,
) -> None:
    report.append("")
    report.append(f"Actual audio length: {format_duration(result.actual_seconds)}")
    report.append(f"Finished: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")

    write_report(output_plan.report_path, report)

    if settings.verbosity == "detailed":
        if output_plan.output_format in {"mp3", "both"}:
            say("MP3 tagging and verification complete.")
        if result.m4b_result is not None:
            say(f"M4B verified: {result.m4b_result.chapter_count} chapters.")
        say(f"Actual audio length: {format_duration(result.actual_seconds)}.")
    say(f"Report saved: {output_plan.report_path.name}")
    say(f"Done: {book.title}")


def process_source(
    source_path: Path,
    settings: Settings,
    run_authors: list[str],
    force: bool,
    paths: ProjectPaths,
    options: Optional[ConversionOptions] = None,
) -> ConversionOutcome:
    options = options or ConversionOptions()
    if settings.verbosity != "quiet":
        say(f"Reading {source_path.name}.")
    while True:
        book = _prepare_book(
            source_path,
            settings,
            run_authors,
            paths,
            options,
        )
        _announce_book_analysis(book, settings)

        try:
            track_plan = _review_track_plan(book, settings, options)
            break
        except GoBack:
            continue

    if track_plan is None:
        return ConversionOutcome.CANCELLED

    output_plan = _prepare_output_plan(book, settings, paths)
    report = _initial_conversion_report(
        book,
        track_plan,
        output_plan,
        settings,
    )
    result = _run_conversion(
        book=book,
        track_plan=track_plan,
        output_plan=output_plan,
        settings=settings,
        force=force,
        report=report,
        jobs=options.jobs,
    )
    _finish_conversion(
        book=book,
        output_plan=output_plan,
        result=result,
        report=report,
        settings=settings,
    )

    return ConversionOutcome.COMPLETED
