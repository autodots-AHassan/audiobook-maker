import argparse
import fcntl
import sys
import traceback
from dataclasses import replace
from importlib.resources import files
from pathlib import Path
from time import monotonic
from typing import Optional

from .audio import format_duration
from .common import (
    DEBUG,
    MAX_SPEECH_RATE,
    MIN_SPEECH_RATE,
    SAMPLE_RATE,
    SUPPORTED_EXTENSIONS,
    VERSION,
    BeautifulSoup,
    ConversionOptions,
    ProjectPaths,
    Settings,
    check_tool,
    docx,
    say,
)
from .files import find_supported_sources, handle_successful_original
from .migration import migrate_legacy_installation
from .notifications import PROMPT_OVERRIDE, PROMPT_SETTINGS, notify_run_complete
from .pipeline import ConversionOutcome, process_source
from .settings import (
    FEEDBACK_LABELS,
    SETTING_LABELS,
    VERBOSITY_LEVELS,
    GoBack,
    QuitRequested,
    check_voice,
    choose_book_original_action,
    choose_run_original_action,
    confirm_settings,
    get_installed_voices,
    load_settings,
    original_action_description,
    reset_settings,
    save_settings,
    setting_description,
)


def speech_rate(value: str) -> int:
    try:
        rate = int(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("Speech rate must be a whole number.") from error
    if not MIN_SPEECH_RATE <= rate <= MAX_SPEECH_RATE:
        raise argparse.ArgumentTypeError(
            f"Speech rate must be between {MIN_SPEECH_RATE} and {MAX_SPEECH_RATE}."
        )
    return rate


def job_count(value: str) -> int:
    try:
        jobs = int(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("Worker count must be a whole number.") from error
    if jobs < 1:
        raise argparse.ArgumentTypeError("Worker count must be at least 1.")
    return jobs


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=f"Audiobook Maker {VERSION}. Convert PDF, TXT, DOCX, and EPUB sources into chapterised MP3, M4B, or combined audiobooks.",
        epilog="Put source files in the 'Books to Convert' folder. Supported files: .pdf, .txt, .docx, and .epub. Audiobook Maker suggests title and author, reviews front matter, creates MP3 or M4B output, embeds chapters, metadata and cover art when available, verifies durations, and saves reports.",
    )
    source_group = parser.add_mutually_exclusive_group()
    source_group.add_argument(
        "--source",
        type=Path,
        metavar="FILE",
        help="Process one explicit PDF, TXT, DOCX, or EPUB source file.",
    )
    source_group.add_argument(
        "--all",
        dest="process_all",
        action="store_true",
        help="Process every supported source in the Books to Convert folder.",
    )
    parser.add_argument(
        "--non-interactive",
        "--yes",
        dest="non_interactive",
        action="store_true",
        help="Run without prompts, using command-line choices, saved settings, and defaults.",
    )
    parser.add_argument("--title", help="Override the detected title. Only valid with --source.")
    parser.add_argument("--author", help="Override the detected author for this run.")
    parser.add_argument(
        "--front-matter",
        choices=["keep", "skip"],
        help="In non-interactive mode, keep or skip all detected front matter.",
    )
    parser.add_argument(
        "--output",
        choices=["mp3", "m4b", "both"],
        help="Override the saved output format for this run.",
    )
    parser.add_argument(
        "--original",
        choices=["keep", "archive", "trash"],
        help="Choose what happens to successfully converted source files.",
    )
    parser.add_argument(
        "--project-dir",
        type=Path,
        metavar="FOLDER",
        help="Use this project folder for the current run.",
    )
    parser.add_argument(
        "--force", action="store_true", help="Remake MP3 files even if they already exist."
    )
    parser.add_argument("--voice", help="Override the saved macOS voice for this run.")
    parser.add_argument(
        "--rate",
        type=speech_rate,
        metavar="WPM",
        help=f"Override the saved speech rate for this run ({MIN_SPEECH_RATE}-{MAX_SPEECH_RATE} words per minute).",
    )
    parser.add_argument(
        "--bitrate",
        type=int,
        choices=[128, 192, 256, 320],
        help="Override the saved MP3 bitrate for this run.",
    )
    parser.add_argument(
        "--jobs",
        type=job_count,
        metavar="N",
        help=(
            "Process up to N tracks concurrently. "
            "Defaults to the number of CPU cores; use 1 for serial processing."
        ),
    )
    parser.add_argument(
        "--verbosity", choices=VERBOSITY_LEVELS, help="Set the amount of conversion progress for this run."
    )
    for key, label in FEEDBACK_LABELS.items():
        parser.add_argument(
            f"--{key.replace('_', '-')}", choices=("on", "off"),
            help=f"Turn {label.lower()} on or off for this run.",
        )
    parser.add_argument(
        "--migrate-from-v1", action="store_true",
        help="Remove the legacy installer’s command link and exit. Run this from the Homebrew installation.",
    )
    parser.add_argument("--debug", action="store_true", help="Show raw tool diagnostics on failure.")
    parser.add_argument(
        "--reset-setting", metavar="NAME",
        choices=["all", *(key.replace("_", "-") for key in SETTING_LABELS)],
        help="Restore the default for a saved setting, or use all to reset every setting, then exit.",
    )
    parser.add_argument(
        "--settings",
        action="store_true",
        help="Show current settings and project folders, then exit.",
    )
    parser.add_argument(
        "--changelog", action="store_true", help="Show the built-in changelog, then exit."
    )
    parser.add_argument(
        "--version", action="store_true", help="Show the script version, then exit."
    )

    args = parser.parse_args()

    if args.title and args.source is None:
        parser.error("--title requires --source.")

    automation_choices = [
        args.source,
        args.process_all,
        args.title,
        args.author,
        args.front_matter,
        args.output,
        args.original,
        args.project_dir,
    ]
    if any(value is not None and value is not False for value in automation_choices):
        args.non_interactive = True

    return args


def conversion_options_from_args(args: argparse.Namespace) -> ConversionOptions:
    return ConversionOptions(
        non_interactive=getattr(args, "non_interactive", False),
        source=getattr(args, "source", None),
        process_all=getattr(args, "process_all", False),
        title=getattr(args, "title", None),
        author=getattr(args, "author", None),
        front_matter=getattr(args, "front_matter", None),
        jobs=getattr(args, "jobs", None),
    )


def show_settings(settings: Settings, paths: Optional[ProjectPaths]) -> None:

    say(f"Audiobook Maker {VERSION}")

    for key, label in SETTING_LABELS.items():
        say(f"{label}: {setting_description(key, settings)}")
    say(f"Sample rate: {SAMPLE_RATE / 1000:.1f} kHz")
    if paths is None:
        return

    say(f"Source folder: {paths.source_dir}")

    say(f"Finished audiobooks folder: {paths.finished_dir}")

    say(f"Converted originals folder: {paths.converted_originals_dir}")

    say(f"Reports folder: {paths.reports_dir}")


def show_changelog() -> None:
    changelog = files("audiobook_maker").joinpath("CHANGELOG.md").read_text(encoding="utf-8")
    say(changelog.strip())


def _apply_cli_settings(
    settings: Settings,
    args: argparse.Namespace,
) -> Settings:

    voice = getattr(args, "voice", None)

    rate = getattr(args, "rate", None)

    bitrate = getattr(args, "bitrate", None)

    output = getattr(args, "output", None)

    original = getattr(args, "original", None)

    project_dir = getattr(args, "project_dir", None)

    if voice:
        settings.voice = voice

    if rate is not None:
        settings.rate = rate

    if bitrate:
        settings.bitrate = bitrate

    if output:
        settings.output_format = output

    if original:
        settings.original_action = original

    if project_dir:
        settings.project_dir = project_dir.expanduser()

    verbosity = getattr(args, "verbosity", None)
    if verbosity:
        settings.verbosity = verbosity
    for key in FEEDBACK_LABELS:
        value = getattr(args, key, None)
        if value is not None:
            setattr(settings, key, value == "on")
    return settings


def _resolve_sources(
    args: argparse.Namespace,
    paths: ProjectPaths,
) -> list[Path]:

    explicit_source = getattr(args, "source", None)

    if explicit_source is not None:
        source = explicit_source.expanduser()

        if not source.exists():
            raise RuntimeError(f"Source file was not found: {source}")

        if not source.is_file():
            raise RuntimeError(f"Source path is not a file: {source}")

        if source.suffix.lower() not in SUPPORTED_EXTENSIONS:
            raise RuntimeError("Unsupported source type. Supported files: PDF, TXT, DOCX, EPUB.")
        return [source]

    return find_supported_sources(paths.source_dir)


def _validate_non_interactive_settings(
    settings: Settings,
) -> None:
    missing = []

    if settings.project_dir is None:
        missing.append("--project-dir or a saved project folder")

    if settings.output_format not in {"mp3", "m4b", "both"}:
        missing.append("--output or a saved output format")

    if settings.original_action not in {"keep", "archive", "trash"}:
        missing.append("--original or a saved original-file action")

    if missing:
        raise RuntimeError("Non-interactive mode needs " + ", ".join(missing) + ".")


def _check_voice_non_interactively(voice: str) -> str:
    available = get_installed_voices()

    if voice not in available:
        raise RuntimeError(
            f'The voice "{voice}" is not installed on this Mac. '
            "Choose an installed voice with --voice."
        )

    return voice


def main() -> int:
    args = parse_args()
    debug_token = DEBUG.set(getattr(args, "debug", False))
    prompt_token = PROMPT_SETTINGS.set(None)
    prompt_option = getattr(args, "spoken_prompts", None)
    override_token = PROMPT_OVERRIDE.set(None if prompt_option is None else prompt_option == "on")
    try:
        return _run(args)
    except (QuitRequested, KeyboardInterrupt, EOFError):
        say("Run cancelled.")
        return 130
    except (RuntimeError, OSError) as error:
        print(f"Error: {error}", file=sys.stderr, flush=True)
        if DEBUG.get():
            traceback.print_exc()
        return 1
    finally:
        PROMPT_OVERRIDE.reset(override_token)
        PROMPT_SETTINGS.reset(prompt_token)
        DEBUG.reset(debug_token)


def _run(args: argparse.Namespace) -> int:
    options = conversion_options_from_args(args)
    if args.version:
        say(VERSION)
        return 0
    if args.changelog:
        show_changelog()
        return 0

    if getattr(args, "migrate_from_v1", False):
        migrate_legacy_installation()
        return 0

    saved = load_settings()
    reset_key = getattr(args, "reset_setting", None)
    if reset_key:
        reset_settings(saved, reset_key.replace("-", "_"))
        say("Settings reset.")
        return 0

    if args.settings:
        settings = _apply_cli_settings(replace(saved), args)
        paths = ProjectPaths.from_project_dir(settings.project_dir) if settings.project_dir else None
        show_settings(settings, paths)
        return 0

    PROMPT_SETTINGS.set(saved)
    if options.non_interactive:
        settings = _apply_cli_settings(replace(saved), args)
        _validate_non_interactive_settings(settings)
        settings.voice = _check_voice_non_interactively(settings.voice)
        run_original_action = settings.original_action
    else:
        say(f"Audiobook Maker {VERSION}")
        while True:
            try:
                saved = confirm_settings(saved)
                settings = _apply_cli_settings(replace(saved), args)
                settings.voice = check_voice(settings.voice)
                if not getattr(args, "voice", None) and saved.voice != settings.voice:
                    saved.voice = settings.voice
                    save_settings(saved)
                run_original_action = choose_run_original_action(settings.original_action or "archive")
                break
            except GoBack:
                continue

    if settings.project_dir is None:
        raise RuntimeError("Project folder was not configured.")
    paths = ProjectPaths.from_project_dir(settings.project_dir)
    for folder in paths.required_directories():
        folder.mkdir(parents=True, exist_ok=True)

    check_tool("say")
    check_tool("ffmpeg")
    check_tool("ffprobe")

    with (paths.project_dir / ".audiobook-maker.lock").open("a") as lock:
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise RuntimeError("Another conversion is using this project folder.") from error
        return _convert_sources(args, options, settings, paths, run_original_action)


def _convert_sources(
    args: argparse.Namespace,
    options: ConversionOptions,
    settings: Settings,
    paths: ProjectPaths,
    run_original_action: Optional[str],
) -> int:
    sources = _resolve_sources(args, paths)
    if not sources:
        say(f"No supported files found in: {paths.source_dir}")
        say("Supported files: PDF, TXT, DOCX, EPUB.")
        return 0

    if any(path.suffix.lower() == ".pdf" for path in sources):
        check_tool("pdftotext")

    if any(path.suffix.lower() == ".docx" for path in sources) and docx is None:
        raise RuntimeError(
            "Missing DOCX support. Reinstall Audiobook Maker with Homebrew."
        )

    if any(path.suffix.lower() == ".epub" for path in sources) and BeautifulSoup is None:
        raise RuntimeError("Missing EPUB support. Reinstall Audiobook Maker with Homebrew.")

    if settings.verbosity != "quiet":
        say(f"Found {len(sources)} source file(s).")
    if settings.verbosity == "detailed":
        for extension in sorted(SUPPORTED_EXTENSIONS):
            count = sum(path.suffix.lower() == extension for path in sources)
            say(f"{extension[1:].upper()}: {count}")

    run_authors: list[str] = []
    completed = 0
    failed = 0

    started = monotonic()
    for index, source in enumerate(sources, start=1):
        if settings.verbosity != "quiet":
            say(f"Source {index} of {len(sources)}")

        try:
            outcome = process_source(
                source,
                settings,
                run_authors,
                args.force,
                paths,
                options,
            )

            if outcome is ConversionOutcome.COMPLETED:
                action = run_original_action or "keep"

                if not options.non_interactive and run_original_action == "ask":
                    try:
                        action, apply_to_remaining = choose_book_original_action(source.name)
                    except GoBack:
                        action, apply_to_remaining = "keep", False

                    if apply_to_remaining:
                        run_original_action = action
                        say(
                            "This choice will also apply to all remaining "
                            "successful books in this run: "
                            f"{original_action_description(action)}"
                        )

                original_result = handle_successful_original(
                    source,
                    action,
                    paths.converted_originals_dir,
                )
                say(original_result)
                completed += 1
        except QuitRequested:
            raise
        except Exception as error:
            failed += 1
            say("")
            say(f"Failed: {source.name}")
            say(str(error))
            if DEBUG.get():
                traceback.print_exc()

    say("")
    say("Run complete.")
    say(f"Books completed: {completed}")
    say(f"Books failed: {failed}")
    if settings.verbosity != "quiet":
        say(f"Elapsed: {format_duration(monotonic() - started)}.")
    say(f"Finished audiobooks are in: {paths.finished_dir}")
    notify_run_complete(completed, failed, settings)

    return 1 if failed else 0
