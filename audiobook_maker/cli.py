import argparse
import fcntl
import os
import subprocess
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
    SETTINGS_PATH,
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
from .notifications import PROMPT_OVERRIDE, PROMPT_SETTINGS, notify_run_complete, run_summary
from .pipeline import ConversionOutcome, process_source
from .settings import (
    FEEDBACK_LABELS,
    SETTING_LABELS,
    VERBOSITY_LEVELS,
    change_settings,
    check_voice,
    choose_book_original_action,
    choose_run_original_action,
    forget_settings,
    friendly_path,
    get_installed_voices,
    load_settings,
    prepare_settings,
    reset_settings,
    save_settings,
    setting_description,
    settings_files,
)
from .system import (
    PIPER_SUGGESTED_VOICE,
    check_speech_engine,
    install_hint,
    list_voices,
    piper_download_command,
    piper_installed,
    piper_voices_dir,
    speech_engine_name,
)
from .terminal import GoBack, Selection, choose

NAVIGATION = "Use Up and Down to move, Return to select, Escape to go back, and r to repeat."
REPEAT_HELP = (
    "While typing a search, r is part of the query. Use an arrow key, then r to repeat. "
    "In text fields, press r then Return. At the reading speed prompt, r repeats immediately."
)


def speech_rate(value: str) -> int:
    message = f"Use a whole number from {MIN_SPEECH_RATE} to {MAX_SPEECH_RATE} for --rate."
    try:
        rate = int(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError(message) from error
    if not MIN_SPEECH_RATE <= rate <= MAX_SPEECH_RATE:
        raise argparse.ArgumentTypeError(message)
    return rate


def job_count(value: str) -> int:
    message = "Use a whole number of at least 1 for --jobs."
    try:
        jobs = int(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError(message) from error
    if jobs < 1:
        raise argparse.ArgumentTypeError(message)
    return jobs


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="audiobook",
        description="Turn PDF, EPUB, DOCX and TXT books into MP3 or M4B audiobooks using a voice on your computer.",
        epilog="Run audiobook to choose a book, or audiobook --settings to change your preferences. "
        + f"{NAVIGATION} {REPEAT_HELP}",
    )
    source_group = parser.add_mutually_exclusive_group()
    source_group.add_argument(
        "--source",
        type=Path,
        metavar="FILE",
        help="Convert one book from the given path.",
    )
    source_group.add_argument(
        "--all",
        dest="process_all",
        action="store_true",
        help="Convert all books in Books to Convert.",
    )
    parser.add_argument(
        "--non-interactive",
        "--yes",
        dest="non_interactive",
        action="store_true",
        help="Convert without asking questions.",
    )
    parser.add_argument("--title", help="Override the detected title. Only valid with --source.")
    parser.add_argument("--author", help="Override the detected author for this run.")
    parser.add_argument(
        "--front-matter",
        choices=["keep", "skip"],
        help="Keep or skip opening material in an unattended conversion.",
    )
    parser.add_argument(
        "--output",
        choices=["mp3", "m4b", "both"],
        help="Choose the audio format for this run.",
    )
    parser.add_argument(
        "--original",
        choices=["keep", "archive", "trash"],
        help="Choose what happens to original books after conversion.",
    )
    parser.add_argument(
        "--project-dir",
        type=Path,
        metavar="FOLDER",
        help="Use this project folder for the current run.",
    )
    parser.add_argument(
        "--force", action="store_true", help="Remake existing MP3 chapters."
    )
    parser.add_argument(
        "--voice",
        help=f"Use this {speech_engine_name()} voice for this run. See --voices for the installed voices.",
    )
    parser.add_argument(
        "--rate",
        type=speech_rate,
        metavar="WPM",
        help=f"Reading speed in words per minute, {MIN_SPEECH_RATE} to {MAX_SPEECH_RATE}.",
    )
    parser.add_argument(
        "--bitrate",
        type=int,
        choices=[128, 192, 256, 320],
        help="Set MP3 quality for this run in kilobits per second.",
    )
    parser.add_argument(
        "--jobs",
        type=job_count,
        metavar="N",
        help=(
            "Process up to N chapters at once. Use 1 to process them one at a time."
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
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument(
        "--migrate-from-v1", action="store_true",
        help="Switch from the old installer. Run this from the Homebrew copy.",
    )
    parser.add_argument("--debug", action="store_true", help="Show technical details when something goes wrong.")
    modes.add_argument(
        "--reset-setting", metavar="NAME",
        choices=["all", *(key.replace("_", "-") for key in SETTING_LABELS)],
        help="Restore the default for a saved setting, or use all to reset every setting, then exit.",
    )
    modes.add_argument(
        "--forget-settings", action="store_true",
        help="Delete saved settings, keeping books, audiobooks and reports, then exit.",
    )
    modes.add_argument("--voices", action="store_true", help="List the installed voices, then exit.")
    modes.add_argument(
        "--download-voice", nargs="*", metavar="VOICE",
        help="Download Piper voices, such as en_US-lessac-medium, then exit. "
             "Give no name to list every voice you can download.",
    )
    modes.add_argument("--settings", action="store_true", help="Open settings for editing.")
    modes.add_argument("--show-settings", action="store_true", help="Display settings and exit.")
    modes.add_argument("--changelog", action="store_true", help="Show what changed in each release.")
    modes.add_argument("--version", action="store_true", help="Show the installed version.")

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


def show_settings(settings: Settings) -> None:
    say(f"Audiobook Maker {VERSION}")
    for key, label in SETTING_LABELS.items():
        say(f"{label}: {setting_description(key, settings)}")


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
            raise RuntimeError(f"Could not find {source.name}. Check the book name and location.")

        if not source.is_file():
            raise RuntimeError(f"{source.name} is a folder. Choose a book file.")

        if source.suffix.lower() not in SUPPORTED_EXTENSIONS:
            raise RuntimeError("Choose a PDF, EPUB, DOCX or TXT book.")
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
            f"{voice} is unavailable. Choose a voice in audiobook --settings or use --voice."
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
    except (KeyboardInterrupt, EOFError):
        say("Cancelled.")
        return 130
    except BrokenPipeError:
        # Output was piped to a command that stopped reading, such as head.
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return 0
    except (RuntimeError, OSError) as error:
        print(error_message(error), file=sys.stderr, flush=True)
        if DEBUG.get():
            traceback.print_exc()
        return 1
    finally:
        PROMPT_OVERRIDE.reset(override_token)
        PROMPT_SETTINGS.reset(prompt_token)
        DEBUG.reset(debug_token)


def error_message(error: Exception) -> str:
    if DEBUG.get():
        return str(error)
    if isinstance(error, PermissionError):
        return "Audiobook Maker could not access a file or folder. Check its permissions and try again."
    if isinstance(error, OSError):
        return "Audiobook Maker could not read or save a file. Check the folder and available disk space."
    if isinstance(error, (RuntimeError, ValueError)):
        return str(error)
    return "This book could not be read. Check that it opens on this computer, or try another copy."


def _download_voices(names: list[str]) -> int:
    if not piper_installed():
        say(f"Piper is not installed. {install_hint('piper')}")
        return 1
    if not names:
        say("Piper voices you can download. Listen to samples at "
            "https://rhasspy.github.io/piper-samples/ and check each voice's licence there.")
    else:
        say(f"Downloading to {piper_voices_dir()}.")
        piper_voices_dir().mkdir(parents=True, exist_ok=True)
    result = subprocess.run(piper_download_command(names))
    if result.returncode != 0:
        say("The download did not finish. Check the voice name and your internet connection. "
            f"For example: audiobook --download-voice {PIPER_SUGGESTED_VOICE}")
        return 1
    if names:
        say("Done. Run audiobook --voices to see your Piper voices.")
    return 0


def _forget_settings(args: argparse.Namespace) -> int:
    found = settings_files()
    if not found:
        say("There are no saved settings to delete.")
        return 0
    if not getattr(args, "non_interactive", False):
        say(f"Saved settings: {SETTINGS_PATH}")
        say("Books, finished audiobooks, chapter text and reports are not affected.")
        answer = input("Type delete to remove your saved settings, or press Return to keep them. ")
        if answer.strip().casefold() != "delete":
            say("Settings kept.")
            return 0
    removed = forget_settings()
    say(f"Deleted {len(removed)} settings {'file' if len(removed) == 1 else 'files'}.")
    return 0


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

    if getattr(args, "voices", False):
        check_speech_engine()
        say(f"{speech_engine_name()} voices. Use the first column with --voice.")
        for identifier, label in list_voices():
            say(identifier if identifier == label else f"{identifier}  {label}")
        return 0

    if getattr(args, "download_voice", None) is not None:
        return _download_voices(args.download_voice)

    if getattr(args, "forget_settings", False):
        return _forget_settings(args)

    if getattr(args, "show_settings", False):
        show_settings(_apply_cli_settings(load_settings(read_only=True), args))
        return 0

    saved = load_settings()
    reset_key = getattr(args, "reset_setting", None)
    if reset_key:
        reset_settings(saved, reset_key.replace("-", "_"))
        say("Settings reset.")
        return 0

    PROMPT_SETTINGS.set(saved)
    if getattr(args, "settings", False):
        say(NAVIGATION)
        change_settings(saved)
        return 0

    if options.non_interactive:
        settings = _apply_cli_settings(replace(saved), args)
        _validate_non_interactive_settings(settings)
        settings.voice = _check_voice_non_interactively(settings.voice)
        return _run_project(args, options, settings, Selection())

    say(f"Audiobook Maker {VERSION}")
    say(NAVIGATION)
    start = Selection("books")
    files: Selection[Optional[Path]] = Selection()
    while True:
        try:
            action = choose("Main menu", [
                ("books", "Choose books"),
                ("settings", "Settings"),
                ("exit", "Exit Audiobook Maker"),
            ], state=start)
        except GoBack:
            return 0
        try:
            if action == "exit":
                return 0
            if action == "settings":
                change_settings(saved)
                continue
            prepare_settings(saved)
            settings = _apply_cli_settings(replace(saved), args)
            settings.voice = check_voice(settings.voice)
            if not getattr(args, "voice", None) and saved.voice != settings.voice:
                saved.voice = settings.voice
                save_settings(saved)
            return _run_project(args, options, settings, files)
        except GoBack:
            continue


def _run_project(
    args: argparse.Namespace, options: ConversionOptions, settings: Settings,
    selection: Selection[Optional[Path]],
) -> int:
    if settings.project_dir is None:
        raise RuntimeError("Project folder was not configured.")
    paths = ProjectPaths.from_project_dir(settings.project_dir)
    for folder in paths.required_directories():
        folder.mkdir(parents=True, exist_ok=True)

    check_speech_engine()
    check_tool("ffmpeg")
    check_tool("ffprobe")

    with (paths.project_dir / ".audiobook-maker.lock").open("a") as lock:
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise RuntimeError("Another conversion is using this project folder.") from error
        return _convert_sources(args, options, settings, paths, selection)


def _convert_sources(
    args: argparse.Namespace,
    options: ConversionOptions,
    settings: Settings,
    paths: ProjectPaths,
    selection: Selection[Optional[Path]],
) -> int:
    while True:
        sources = _resolve_sources(args, paths)
        if not sources:
            say(f"No books found. Copy a PDF, EPUB, DOCX or TXT book to {friendly_path(paths.source_dir)}.")
            return 0
        original = settings.original_action or "keep"
        if options.non_interactive:
            return _convert_books(args, options, settings, paths, sources, original)

        choices = [(source, source.name) for source in sources]
        if len(sources) > 1:
            choices.insert(0, (None, "All books"))
        selected = choose("Books to convert", choices, state=selection, searchable=len(sources) > 5)
        try:
            original = choose_run_original_action(original)
            status = _convert_books(
                args, options, settings, paths,
                sources if selected is None else [selected], original,
            )
            if status == 0:
                return 0
            retry = choose("Conversion needs attention", [
                (True, "Choose another book"), (False, "Exit Audiobook Maker"),
            ])
            if not retry:
                return status
        except GoBack:
            continue


def _convert_books(
    args: argparse.Namespace, options: ConversionOptions, settings: Settings,
    paths: ProjectPaths, sources: list[Path], run_original_action: str,
) -> int:
    if any(path.suffix.lower() == ".pdf" for path in sources):
        check_tool("pdftotext")

    if any(path.suffix.lower() == ".docx" for path in sources) and docx is None:
        raise RuntimeError(
            "Missing DOCX support. Reinstall Audiobook Maker with Homebrew."
        )

    if any(path.suffix.lower() == ".epub" for path in sources) and BeautifulSoup is None:
        raise RuntimeError("Missing EPUB support. Reinstall Audiobook Maker with Homebrew.")

    run_authors: list[str] = []
    completed = 0
    failed = 0

    started = monotonic()
    skipped = 0
    original_errors = 0
    for source in sources:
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

                completed += 1
                try:
                    original_result = handle_successful_original(
                        source, action, paths.converted_originals_dir,
                    )
                except (RuntimeError, OSError) as error:
                    original_errors += 1
                    say(f"Your audiobook is ready. Could not move the original. {error_message(error)}")
                else:
                    if action != "keep" or settings.verbosity == "detailed":
                        say(original_result)
            else:
                skipped += 1
        except GoBack:
            raise
        except Exception as error:
            failed += 1
            say(f"Could not convert {source.name}. {error_message(error)}")
            if DEBUG.get():
                traceback.print_exc()

    if completed != 1 or failed or skipped:
        say(run_summary(completed, failed, skipped))
    if settings.verbosity != "quiet" and completed:
        say(f"Time taken: {format_duration(monotonic() - started)}.")
    if completed:
        say(f"Listen in {friendly_path(paths.finished_dir)}.")
    if completed or failed:
        notify_run_complete(completed, failed, settings)

    return 1 if failed or original_errors else 0
