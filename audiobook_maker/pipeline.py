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
    classify_front_section,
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
    report_progress,
    say,
)
from .extractors import extract_source_text
from .files import unique_filename, write_report
from .m4b import M4BChapter, create_m4b
from .notifications import Speech
from .settings import choose_author, choose_title, confirm, output_format_description
from .system import narrator_label
from .terminal import GoBack, Selection, choose
from .text_utils import (
    clean_heading_for_filename,
    pretty_title_from_filename,
    preview_text,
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

    if not words_total:
        message = "This book has no readable text. Try another copy."
        if extracted.source_type == "PDF":
            message = "This PDF has no readable text. Use a copy with selectable text."
        raise ValueError(message)
    if extracted.source_type == "PDF" and words_total < 100:
        warnings.append("Only a little text was found. If pages are missing, use a PDF with selectable text.")

    front_sections, main_sections, main_start = split_book_text(text)

    if len(main_sections) == 1:
        warnings.append("The main text will be read as one chapter.")

    if len(main_sections) > 150:
        warnings.append("The book has many chapter breaks. Check the chapters in your finished audiobook.")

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


@dataclass(frozen=True)
class FrontSectionSummary:
    heading: str
    assessment: str
    words: int
    preview: str


@dataclass(frozen=True)
class BookAnalysis:
    source_type: str
    suggested_title: str
    suggested_author: str
    words_total: int
    main_start: str
    main_headings: list[str]
    front_sections: list[FrontSectionSummary]
    warnings: list[str]
    details: list[str]
    has_cover_art: bool


def analyse_source(source_path: Path, settings: Settings, paths: ProjectPaths) -> BookAnalysis:
    """Extract and analyse a book without converting it, for review in the web interface."""
    (
        extracted,
        _safe_guess,
        suggested_title,
        suggested_author,
        words_total,
        warnings,
        front_sections,
        main_sections,
        main_start,
    ) = _analyse_extracted_book(source_path, settings, paths)

    return BookAnalysis(
        source_type=extracted.source_type,
        suggested_title=suggested_title,
        suggested_author=suggested_author,
        words_total=words_total,
        main_start=main_start,
        main_headings=[section.heading for section in main_sections],
        front_sections=[
            FrontSectionSummary(
                heading=section.heading or "Opening Material",
                assessment=classify_front_section(section),
                words=word_count(section.text),
                preview=preview_text(section.text),
            )
            for section in front_sections
        ],
        warnings=warnings,
        details=list(extracted.details),
        has_cover_art=bool(extracted.cover_art),
    )


def _choose_book_identity(
    source_path: Path,
    suggested_title: str,
    suggested_author: Optional[str],
    run_authors: list[str],
    options: ConversionOptions,
) -> tuple[str, str]:
    if options.non_interactive:
        return options.title or suggested_title, options.author or suggested_author or "Unknown Author"
    return suggested_title, suggested_author or "Unknown Author"


def _prepare_book(
    source_path: Path,
    settings: Settings,
    run_authors: list[str],
    paths: ProjectPaths,
    options: ConversionOptions,
) -> PreparedBook:
    (
        extracted,
        _safe_guess,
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
    if settings.verbosity == "detailed":
        say(f"Found {book.words_total} words in {len(book.main_sections)} main sections.")
    for warning in book.warnings:
        if settings.verbosity != "quiet" or book.source_type == "PDF":
            say(warning)


def _review_track_plan(
    book: PreparedBook,
    settings: Settings,
    options: ConversionOptions,
    run_authors: Optional[list[str]] = None,
) -> Optional[TrackPlan]:
    if options.non_interactive:
        if options.front_matter_keep is not None:
            wanted = set(options.front_matter_keep)
            kept = [section for index, section in enumerate(book.front_sections) if index in wanted]
        else:
            kept = book.front_sections if options.front_matter == "keep" else []
        tracks = build_track_plan(book.title, book.author, kept, book.main_sections)
        return TrackPlan(tracks=tracks, kept_front=kept,
                         kept_words=sum(word_count(section.text) for section in tracks))

    authors = run_authors if run_authors is not None else []
    decisions = [True] * len(book.front_sections)
    menu = Selection("opening" if decisions else "create")
    while True:
        choices = [
            ("create", "Create audiobook"),
            ("title", f"Title. {book.title}"),
            ("author", f"Author. {book.author}"),
        ]
        if decisions:
            choices.append(("opening", f"Opening sections. {sum(decisions)} of {len(decisions)} included"))
        choices.append(("skip", "Skip this book"))
        action = choose(f"{book.title}, by {book.author}", choices, state=menu)
        try:
            if action == "skip":
                return None
            if action == "title":
                book.title = choose_title(book.source_path, book.title)
                book.book_title = safe_filename(book.title)
            elif action == "author":
                book.author = choose_author(book.source_path, book.author, authors)
            elif action == "opening":
                review_front_matter(book.front_sections, decisions)
            else:
                kept = [section for section, keep in zip(book.front_sections, decisions) if keep]
                tracks = build_track_plan(book.title, book.author, kept, book.main_sections)
                words = sum(word_count(section.text) for section in tracks)
                duration = format_duration(estimate_duration_seconds(words, settings.rate))
                if confirm(f"Create about {duration} of audio? Press Control-C to stop once recording starts.", default=True,
                           yes="Start conversion", no="Keep reviewing"):
                    if book.author in authors:
                        authors.remove(book.author)
                    authors.insert(0, book.author)
                    return TrackPlan(tracks=tracks, kept_front=kept, kept_words=words)
        except GoBack:
            continue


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
        f"Conversion report for {book.title}",
        f"Audiobook Maker {VERSION}",
        f"Original book: {book.source_path.name}",
        f"Original format: {book.source_type}",
        f"Author: {book.author}",
        f"Narration voice: {settings.voice}",
        f"Reading speed: {settings.rate} words per minute",
        f"Output format: {output_format_description(output_plan.output_format)}",
        f"MP3 quality: {settings.bitrate} kilobits per second",
        f"Words in the book: {book.words_total}",
        f"Words read aloud: {track_plan.kept_words}",
        (
            "Estimated listening time: "
            f"{format_duration(estimate_duration_seconds(track_plan.kept_words, settings.rate))}"
        ),
        f"Started: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        "",
        f"Opening sections found: {len(book.front_sections)}",
        f"Opening sections included: {len(track_plan.kept_front)}",
        f"Main sections: {len(book.main_sections)}",
        f"Tracks: {len(track_plan.tracks)}",
        f"Cover image: {'available' if book.extracted.cover_art else 'none found'}",
        "",
    ]

    if book.extracted.details:
        report.append("How the book was read")
        report.extend(f"- {detail}" for detail in book.extracted.details)
        report.append("")

    if book.warnings:
        report.append("Things to check")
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
        shutil.copy2(track.existing_mp3_file, track.mp3_file)
        report_lines.append(f"Skipped existing: {track.mp3_file.name}")
    else:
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

    report_lines.append(f"{track.base_heading}: {format_duration(duration)}")
    if settings.verbosity == "detailed":
        say(f"{track.base_heading} is ready. {format_duration(duration)}.")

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
    if settings.verbosity != "quiet":
        say("Recording the chapters. Press Control-C to cancel.")
    indexed_tracks = list(enumerate(tracks))
    if worker_count > 1:
        indexed_tracks.sort(key=lambda item: (-item[1].word_total, item[0]))

    report_progress(0, len(tracks))
    with Speech() as speech:
        progress = TrackProgress(tracks, force, settings, speech)
        with ThreadPoolExecutor(
            max_workers=worker_count,
            thread_name_prefix="audiobook-track",
        ) as executor:
            # A caller such as the web server can supply its own cancel event.
            cancelled = TRACK_CANCEL.get() or Event()
            futures = {}
            results_by_index = {}
            try:
                # Keep the native speech bridge off the main thread where Python delivers Control-C.
                executor.submit(prepare_speech_voice, settings.voice).result()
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
                    report_progress(len(results_by_index), len(tracks))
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
        message = f"{percent}% of chapter audio is ready. {format_duration(elapsed)} elapsed."
        if percent < 100 and elapsed >= 10 and self.count >= 2:
            remaining = elapsed * (self.total - self.finished) / self.finished
            message += f" About {format_duration(remaining)} left to record."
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
        say("Putting the chapters together in one M4B.")

    cover_path = _write_cover_art_to_temp(
        book.extracted.cover_art,
        temp_dir,
    )

    m4b_result = create_m4b(
        chapters=chapters,
        output_path=output_path,
        title=book.title,
        author=book.author,
        narrator=narrator_label(settings.voice),
        cover_path=cover_path,
        bitrate_kbps=settings.bitrate,
        extra_metadata={
            "date": str(datetime.now().year),
            "encoder": f"Audiobook Maker {VERSION}",
        },
    )

    report.append("")
    report.append(f"Finished M4B: {m4b_result.output_path.name}")
    report.append(f"M4B chapters: {m4b_result.chapter_count}")
    report.append(f"M4B duration: {format_duration(m4b_result.duration_seconds)}")
    report.append("The M4B includes a cover image." if m4b_result.has_cover_art else "The M4B has no cover image.")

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
        worker_count = _conversion_worker_count(jobs, len(prepared_tracks))
        if settings.verbosity == "detailed":
            say(f"Voice: {settings.voice}. Reading at {settings.rate} words per minute.")
        report.append(f"Chapters processed at once: {worker_count}")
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
    report.append(f"Listening time: {format_duration(result.actual_seconds)}")
    report.append(f"Finished: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")

    write_report(output_plan.report_path, report)

    duration = format_duration(result.actual_seconds)
    say(f"{book.title} is ready." if settings.verbosity == "quiet"
        else f"{book.title} is ready. Listening time: {duration}.")
    if settings.verbosity == "detailed":
        say(f"See {output_plan.report_path.name} in Reports.")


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
        say(f"Opening {source_path.name}.")
    book = _prepare_book(source_path, settings, run_authors, paths, options)
    _announce_book_analysis(book, settings)
    track_plan = _review_track_plan(book, settings, options, run_authors)
    if track_plan is None:
        return ConversionOutcome.CANCELLED

    initial_name = safe_filename(pretty_title_from_filename(source_path))
    if book.book_title != initial_name:
        (paths.extracted_text_dir / f"{book.book_title}.txt").write_text(book.text, encoding="utf-8")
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
