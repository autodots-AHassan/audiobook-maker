#!/usr/bin/env python3

import os
import re
import shutil
import subprocess
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional, Protocol

try:
    import docx
except ImportError:
    docx = None

try:
    from bs4 import BeautifulSoup
except ImportError:
    BeautifulSoup = None

from . import __version__
from .system import (
    application_data_dir,
    check_speech_engine,
    default_rate,
    default_voice,
    install_hint,
)

VERSION = f"v{__version__}"
# Defaults follow the speech engine: macOS voices, or eSpeak NG on Linux.
DEFAULT_VOICE = default_voice()
DEFAULT_RATE = default_rate()
MIN_SPEECH_RATE = 80
MAX_SPEECH_RATE = 500
DEFAULT_BITRATE = 192
SAMPLE_RATE = 44100
SUPPORTED_EXTENSIONS = {".pdf", ".txt", ".docx", ".epub"}

# ~/Library/Application Support/Audiobook Maker on macOS, ~/.config/audiobook-maker on Linux.
APPLICATION_SUPPORT_DIR = application_data_dir()
SOURCE_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SETTINGS_DIR = (
    SOURCE_ROOT / ".audiobook-maker-dev"
    if (SOURCE_ROOT / "pyproject.toml").is_file()
    else APPLICATION_SUPPORT_DIR
)
SETTINGS_PATH = Path(
    os.environ.get("AUDIOBOOK_MAKER_SETTINGS_FILE") or DEFAULT_SETTINGS_DIR / "settings.json"
).expanduser()
DEBUG = ContextVar("debug", default=False)


class Cancellation(Protocol):
    def is_set(self) -> bool: ...


TRACK_CANCEL: ContextVar[Optional[Cancellation]] = ContextVar("track_cancel", default=None)


@dataclass(frozen=True)
class ProjectPaths:
    project_dir: Path
    source_dir: Path
    finished_dir: Path
    chapter_text_dir: Path
    extracted_text_dir: Path
    reports_dir: Path
    converted_originals_dir: Path

    @classmethod
    def from_project_dir(cls, project_dir: Path) -> "ProjectPaths":
        project_dir = project_dir.expanduser()
        return cls(
            project_dir=project_dir,
            source_dir=project_dir / "Books to Convert",
            finished_dir=project_dir / "Finished MP3 Audiobooks",
            chapter_text_dir=project_dir / "Chapter Text Files",
            extracted_text_dir=project_dir / "Extracted Full Text",
            reports_dir=project_dir / "Reports",
            converted_originals_dir=project_dir / "Converted Originals",
        )

    def required_directories(self) -> tuple[Path, ...]:
        return (
            self.project_dir,
            self.source_dir,
            self.finished_dir,
            self.chapter_text_dir,
            self.extracted_text_dir,
            self.reports_dir,
            self.converted_originals_dir,
        )


DIVIDER_PATTERN = re.compile(r"(?m)^\s*(?:[*~_\-=]\s*){3,}\s*$")
PAGE_NUMBER_PATTERN = re.compile(r"(?m)^\s*\d+\s*$")
URL_PATTERN = re.compile(r"https?://\S+", re.I)

MAIN_HEADING_PATTERN = re.compile(
    r"""(?imx)
    ^\s*(
        Chapter\s+(?:\d+|[IVXLCDM]+|[A-Za-z]+(?:[-\s][A-Za-z]+)*)(?:\s*[:\-–—]\s*.+)?
        |
        Prologue(?:\s*[:\-–—]\s*.+)?
        |
        Epilogue(?:\s*[:\-–—]\s*.+)?
        |
        Interlude(?:\s*[:\-–—]\s*.+)?
        |
        Part\s+(?:\d+|[IVXLCDM]+|[A-Za-z]+(?:[-\s][A-Za-z]+)*)(?:\s*[:\-–—]\s*.+)?
        |
        Book\s+(?:\d+|[IVXLCDM]+|[A-Za-z]+(?:[-\s][A-Za-z]+)*)(?:\s*[:\-–—]\s*.+)?
        |
        Stave\s+(?:\d+|[IVXLCDM]+|[A-Za-z]+(?:[-\s][A-Za-z]+)*)(?:\s*[:\-–—]\s*.+)?
        |
        Letter\s+(?:\d+|[IVXLCDM]+|[A-Za-z]+(?:[-\s][A-Za-z]+)*)(?:\s*[:\-–—]\s*.+)?
        |
        Short\s+Story(?:\s*[:\-–—]\s*.+)?
        |
        Author'?s\s+Note(?:\s*[:\-–—]\s*.+)?
        |
        Foreword(?:\s*[:\-–—]\s*.+)?
        |
        Afterword(?:\s*[:\-–—]\s*.+)?
        |
        Acknowledgements?(?:\s*[:\-–—]\s*.+)?
        |
        Appendix(?:\s*[:\-–—]\s*.+)?
    )\s*$
    """
)

BARE_MAIN_START_PATTERN = re.compile(r"(?im)^\s*(?:1|I|One)\s*$")

FRONT_LABEL_PATTERN = re.compile(
    r"""(?imx)
    ^\s*(
        Copyright(?:\s+Notice)?
        |Dedication
        |Contents
        |Table\s+of\s+Contents
        |Also\s+by(?:\s+.+)?
        |Praise\s+for(?:\s+.+)?
        |About\s+the\s+Author
        |About\s+the\s+Story
        |Title\s+Page
        |Publisher(?:\s+Information)?
        |ISBN(?:\s+.+)?
        |Disclaimer
        |Summary(?:\s*:.+)?
        |Rating(?:\s*:.+)?
        |Relationships?(?:\s*:.+)?
        |Characters?(?:\s*:.+)?
        |Warnings?(?:\s*:.+)?
        |Additional\s+Tags(?:\s*:.+)?
        |Archive\s+Warnings?(?:\s*:.+)?
        |Category(?:\s*:.+)?
        |Fandom(?:\s*:.+)?
        |Language(?:\s*:.+)?
        |Published(?:\s*:.+)?
        |Updated(?:\s*:.+)?
        |Words(?:\s*:.+)?
        |Chapters(?:\s*:.+)?
        |Status(?:\s*:.+)?
        |Posted\s+originally(?:\s+on)?(?:\s*:.+)?
        |Notes?(?:\s*:.+)?
        |Reviews?(?:\s*:.+)?
        |Favou?rites?(?:\s*:.+)?
        |Follows?(?:\s*:.+)?
        |Story\s+ID(?:\s*:.+)?
        |By\s+.+
        |https?://\S+
    )\s*$
    """
)

LIKELY_REMOVE_RE = re.compile(
    r"copyright|contents|table of contents|also by|praise for|publisher|isbn|http|www\.|rating|relationships?|characters?|warnings?|additional tags|archive warning|category|fandom|language|published|updated|words|chapters|status|posted originally|reviews?|favou?rites?|follows?|story id",
    re.I,
)

LIKELY_KEEP_RE = re.compile(
    r"dedication|prologue|foreword|author'?s note|notes?|acknowledgements?", re.I
)


@dataclass
class Settings:
    voice: str = DEFAULT_VOICE

    rate: int = DEFAULT_RATE

    bitrate: int = DEFAULT_BITRATE

    output_format: Optional[str] = None

    original_action: Optional[str] = None

    project_dir: Optional[Path] = None
    verbosity: str = "standard"
    spoken_prompts: bool = False
    spoken_progress: bool = False
    spoken_completion: bool = False
    completion_sound: bool = False
    notifications: bool = True


@dataclass(frozen=True)
class ConversionOptions:
    non_interactive: bool = False
    source: Optional[Path] = None
    process_all: bool = False
    title: Optional[str] = None
    author: Optional[str] = None
    front_matter: Optional[str] = None
    jobs: Optional[int] = None
    # Indexes of detected front-matter sections to keep; overrides front_matter.
    front_matter_keep: Optional[tuple[int, ...]] = None


@dataclass
class Section:
    heading: str
    text: str
    kind: str = "main"
    kept: bool = True


@dataclass
class SourceBook:
    path: Path
    title: str
    author: str
    text: str
    source_type: str
    warnings: list[str] = field(default_factory=list)


@dataclass
class ExtractedSource:
    text: str
    source_type: str
    metadata_title: Optional[str] = None
    metadata_author: Optional[str] = None
    cover_art: Optional[tuple[str, bytes]] = None
    details: list[str] = field(default_factory=list)


_say_listener: Optional[Callable[[str], None]] = None
_progress_listener: Optional[Callable[[int, int], None]] = None


def set_say_listener(listener: Optional[Callable[[str], None]]) -> None:
    """Send progress messages to a callback instead of standard output (used by the web server)."""
    global _say_listener
    _say_listener = listener


def set_progress_listener(listener: Optional[Callable[[int, int], None]]) -> None:
    """Receive (finished tracks, total tracks) while a book converts."""
    global _progress_listener
    _progress_listener = listener


def report_progress(done: int, total: int) -> None:
    listener = _progress_listener
    if listener is not None:
        listener(done, total)


def say(message: str = "") -> None:
    cleaned = "".join(char for char in message if char.isprintable() or char in "\n\t")
    listener = _say_listener
    if listener is not None:
        listener(cleaned)
        return
    print(cleaned, flush=True)


def run_cancellable(command: list[str]) -> subprocess.CompletedProcess:
    """Run a command, stopping it early if the current cancel event is set."""
    cancelled = TRACK_CANCEL.get()
    if cancelled is None:
        return subprocess.run(command, text=True, capture_output=True)
    if cancelled.is_set():
        raise InterruptedError("Conversion cancelled.")
    with subprocess.Popen(
        command, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE
    ) as process:
        while True:
            try:
                stdout, stderr = process.communicate(timeout=0.1)
                break
            except subprocess.TimeoutExpired:
                if cancelled.is_set():
                    process.kill()
                    process.communicate()
                    raise InterruptedError("Conversion cancelled.") from None
        return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)


def run_command(command: list[str], description: str) -> subprocess.CompletedProcess:
    result = run_cancellable(command)
    if result.returncode != 0:
        message = f"Could not complete {description}."
        if DEBUG.get():
            message += f"\nCommand: {command!r} (status {result.returncode})\n{result.stderr.strip()}"
        raise RuntimeError(message)
    return result


def check_tool(tool_name: str) -> None:
    if shutil.which(tool_name) is not None:
        return

    if tool_name in {"say", "espeak-ng"}:
        check_speech_engine()
        return
    raise RuntimeError(
        f"A component needed for conversion is missing ({tool_name}). {install_hint(tool_name)}"
    )
