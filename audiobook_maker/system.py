"""Operating-system integration: data folders, speech voices, Trash, and notifications.

Audiobook Maker runs on macOS (macOS voices through ``say``) and on Linux
(eSpeak NG voices through ``espeak-ng``). Everything that differs between the
two lives here so the rest of the package stays platform neutral.
"""

import os
import re
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Optional
from urllib.parse import quote

IS_MACOS = sys.platform == "darwin"

MACOS_DEFAULT_VOICE = "Daniel (Enhanced)"
ESPEAK_DEFAULT_VOICE = "en-us"
MACOS_DEFAULT_RATE = 325
ESPEAK_DEFAULT_RATE = 200


def application_data_dir() -> Path:
    """Folder for settings: Application Support on macOS, XDG config on Linux."""
    if IS_MACOS:
        return Path.home() / "Library" / "Application Support" / "Audiobook Maker"
    config_home = os.environ.get("XDG_CONFIG_HOME", "").strip()
    base = Path(config_home) if config_home else Path.home() / ".config"
    return base / "audiobook-maker"


# ----- speech ---------------------------------------------------------------


def speech_engine() -> str:
    """Return "macos" when the say command exists, otherwise "espeak" when espeak-ng does.

    Set AUDIOBOOK_MAKER_SPEECH_ENGINE to "macos" or "espeak" to choose explicitly.
    """
    chosen = os.environ.get("AUDIOBOOK_MAKER_SPEECH_ENGINE", "").strip().lower()
    if chosen in {"macos", "espeak"}:
        return chosen
    if shutil.which("say") is None and shutil.which("espeak-ng") is not None:
        return "espeak"
    return "macos"


def speech_engine_name() -> str:
    return "eSpeak NG" if speech_engine() == "espeak" else "macOS"


def default_voice() -> str:
    return ESPEAK_DEFAULT_VOICE if speech_engine() == "espeak" else MACOS_DEFAULT_VOICE


def default_rate() -> int:
    return ESPEAK_DEFAULT_RATE if speech_engine() == "espeak" else MACOS_DEFAULT_RATE


def narrator_label(voice: str) -> str:
    return f"{speech_engine_name()} {voice}"


def check_speech_engine() -> None:
    if speech_engine() == "espeak":
        if shutil.which("espeak-ng") is None:
            raise RuntimeError(f"Missing required tool: espeak-ng. {install_hint('espeak-ng')}")
        return
    if shutil.which("say") is None:
        raise RuntimeError(
            "No speech engine was found. On macOS the built-in 'say' command is used; "
            f"on Linux install eSpeak NG. {install_hint('espeak-ng')}"
        )


def get_espeak_voices() -> list[tuple[str, str]]:
    """Return (identifier, display name) pairs for the installed espeak-ng voices."""
    result = subprocess.run(["espeak-ng", "--voices"], text=True, capture_output=True)
    if result.returncode != 0:
        raise RuntimeError("Could not list the eSpeak NG voices installed on this computer.")

    voices: list[tuple[str, str]] = []
    seen: set[str] = set()
    for line in result.stdout.splitlines()[1:]:
        parts = line.split()
        # Columns: priority, language, age/gender, voice name, file, other languages.
        if len(parts) < 5 or parts[4].startswith("mb/"):
            continue
        identifier = parts[1]
        if re.fullmatch(r"[a-z0-9-]+", identifier) and identifier not in seen:
            seen.add(identifier)
            voices.append((identifier, parts[3].replace("_", " ")))
    return voices


def get_macos_voices() -> list[str]:
    result = subprocess.run(["say", "-v", "?"], text=True, capture_output=True)
    if result.returncode != 0:
        raise RuntimeError("Could not list the speech voices available on this Mac.")

    voices: list[str] = []
    for line in result.stdout.splitlines():
        details = line.split("#", 1)[0].rstrip()
        parts = details.rsplit(None, 1)
        if len(parts) != 2:
            continue

        voice, language = parts
        if "_" not in language:
            continue

        voice = voice.strip()
        if voice and voice not in voices:
            voices.append(voice)
    return voices


def list_voices() -> list[tuple[str, str]]:
    """Return (identifier, display name) for every installed voice, best default first."""
    if speech_engine() == "espeak":
        voices = [(ident, f"{name} ({ident})") for ident, name in get_espeak_voices()]
        preferred = (ESPEAK_DEFAULT_VOICE, "en-gb", "en")
    else:
        voices = [(name, name) for name in get_macos_voices()]
        preferred = (MACOS_DEFAULT_VOICE, "Daniel", "Samantha", "Alex")

    if not voices:
        raise RuntimeError(f"No usable {speech_engine_name()} speech voices were found.")

    for wanted in reversed(preferred):
        for index, voice in enumerate(voices):
            if voice[0] == wanted:
                voices.insert(0, voices.pop(index))
                break
    return voices


def speak(message: str, voice: Optional[str] = None) -> None:
    """Speak a short message aloud, ignoring failures."""
    if speech_engine() == "espeak":
        command = ["espeak-ng"] + (["-v", voice] if voice else []) + [message]
    else:
        command = ["say"] + (["-v", voice] if voice else []) + [message]
    try:
        subprocess.run(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    except OSError:
        pass


# ----- system tools ---------------------------------------------------------

_LINUX_PACKAGES = {
    # tool: (apt, dnf, pacman, zypper)
    "ffmpeg": ("ffmpeg", "ffmpeg-free", "ffmpeg", "ffmpeg"),
    "ffprobe": ("ffmpeg", "ffmpeg-free", "ffmpeg", "ffmpeg"),
    "pdftotext": ("poppler-utils", "poppler-utils", "poppler", "poppler-tools"),
    "pdftoppm": ("poppler-utils", "poppler-utils", "poppler", "poppler-tools"),
    "espeak-ng": ("espeak-ng", "espeak-ng", "espeak-ng", "espeak-ng"),
}
_LINUX_MANAGERS = (
    ("apt-get", "sudo apt install {}"),
    ("dnf", "sudo dnf install {}"),
    ("pacman", "sudo pacman -S {}"),
    ("zypper", "sudo zypper install {}"),
)


def install_hint(tool_name: str) -> str:
    if IS_MACOS:
        macos = {
            "ffmpeg": "brew install ffmpeg",
            "ffprobe": "brew install ffmpeg",
            "pdftotext": "brew install poppler",
            "pdftoppm": "brew install poppler",
            "espeak-ng": "brew install espeak-ng",
        }
        if tool_name == "say":
            return "The macOS 'say' command could not be found."
        if tool_name in macos:
            return f"Install it with: {macos[tool_name]}"
    elif tool_name in _LINUX_PACKAGES:
        packages = _LINUX_PACKAGES[tool_name]
        for index, (manager, template) in enumerate(_LINUX_MANAGERS):
            if shutil.which(manager):
                return f"Install it with: {template.format(packages[index])}"
        return f"Install the {packages[0]} package with your distribution's package manager."
    return f"Install '{tool_name}' and make sure it is on your PATH."


# ----- Trash ----------------------------------------------------------------


def _freedesktop_trash(path: Path) -> None:
    """Move a file to the user's Trash following the freedesktop.org specification."""
    data_home = os.environ.get("XDG_DATA_HOME", "").strip()
    trash = (Path(data_home) if data_home else Path.home() / ".local" / "share") / "Trash"
    files_dir = trash / "files"
    info_dir = trash / "info"
    files_dir.mkdir(parents=True, exist_ok=True)
    info_dir.mkdir(parents=True, exist_ok=True)

    stem, suffix = path.stem, path.suffix
    name = path.name
    number = 2
    while (files_dir / name).exists() or (info_dir / f"{name}.trashinfo").exists():
        name = f"{stem} ({number}){suffix}"
        number += 1

    info_path = info_dir / f"{name}.trashinfo"
    info_path.write_text(
        "[Trash Info]\n"
        f"Path={quote(str(path.resolve()))}\n"
        f"DeletionDate={datetime.now().strftime('%Y-%m-%dT%H:%M:%S')}\n",
        encoding="utf-8",
    )
    try:
        shutil.move(str(path), str(files_dir / name))
    except Exception:
        info_path.unlink(missing_ok=True)
        raise


def move_to_trash(path: Path) -> str:
    """Move a file to the Bin/Trash. Returns an error description, or "" on success."""
    if IS_MACOS:
        result = subprocess.run(
            [
                "osascript",
                "-e",
                "on run argv",
                "-e",
                'tell application "Finder" to delete POSIX file (item 1 of argv)',
                "-e",
                "end run",
                str(path),
            ],
            text=True,
            capture_output=True,
        )
        # Finder can report an AppleScript error after moving the file.
        if not path.exists():
            return ""
        return result.stderr.strip() or result.stdout.strip() or "macOS gave no error message."

    errors = []
    for command in (["gio", "trash"], ["trash-put"]):
        if shutil.which(command[0]) is None:
            continue
        result = subprocess.run(command + [str(path)], text=True, capture_output=True)
        if not path.exists():
            return ""
        errors.append(result.stderr.strip() or f"{command[0]} failed.")
    try:
        _freedesktop_trash(path)
    except Exception as error:
        errors.append(str(error))
    if not path.exists():
        return ""
    return " ".join(errors) or "The file could not be moved to the Trash."


# ----- notifications --------------------------------------------------------


def send_notification(title: str, message: str, failed: bool = False) -> None:
    """Show a desktop notification, ignoring failures."""
    if IS_MACOS:
        script = (
            "display notification (item 2 of argv) with title (item 1 of argv) "
            "sound name (item 3 of argv)"
        )
        command = [
            "osascript",
            "-e",
            "on run argv",
            "-e",
            script,
            "-e",
            "end run",
            title,
            message,
            "Basso" if failed else "Glass",
        ]
    elif shutil.which("notify-send"):
        urgency = "critical" if failed else "normal"
        command = ["notify-send", "--app-name", "Audiobook Maker", "-u", urgency, title, message]
    else:
        return
    try:
        subprocess.run(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    except OSError:
        pass
