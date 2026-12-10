"""Operating-system integration: data folders, voices, speech, Trash, sounds, notifications.

Audiobook Maker runs on macOS, with macOS voices through the native speech
API or ``say``, and on Linux, with eSpeak NG voices through ``espeak-ng``.
Everything that differs between the two lives here, so the rest of the
package stays platform neutral. This module imports nothing from the package.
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

FREEDESKTOP_SOUNDS = Path("/usr/share/sounds/freedesktop/stereo")


def application_data_dir() -> Path:
    """Folder for settings: Application Support on macOS, XDG config on Linux."""
    if IS_MACOS:
        return Path.home() / "Library" / "Application Support" / "Audiobook Maker"
    config_home = os.environ.get("XDG_CONFIG_HOME", "").strip()
    base = Path(config_home) if config_home else Path.home() / ".config"
    return base / "audiobook-maker"


# ----- speech engine --------------------------------------------------------


def speech_engine() -> str:
    """Return "macos" or "espeak".

    macOS is used when the ``say`` command exists; otherwise eSpeak NG when
    ``espeak-ng`` exists. Set AUDIOBOOK_MAKER_SPEECH_ENGINE to choose explicitly.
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
            raise RuntimeError(
                f"The eSpeak NG voice engine is missing. {install_hint('espeak-ng')}"
            )
        return
    if shutil.which("say") is None:
        if IS_MACOS:
            raise RuntimeError("The macOS speech service is unavailable. Try restarting your Mac.")
        raise RuntimeError(f"No voice engine was found. {install_hint('espeak-ng')}")


def get_espeak_voices() -> list[tuple[str, str]]:
    """Return (identifier, display name) pairs for the installed espeak-ng voices."""
    result = subprocess.run(["espeak-ng", "--voices"], text=True, capture_output=True)
    if result.returncode != 0:
        raise RuntimeError("Could not list the eSpeak NG voices on this computer.")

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


def speak_command(message: str, voice: Optional[str] = None) -> list[str]:
    """Command that speaks a short message aloud with the system voice engine."""
    if speech_engine() == "espeak":
        return ["espeak-ng", *(["-v", voice] if voice else []), "--", message]
    return ["/usr/bin/say", *(["-v", voice] if voice else []), "--", message]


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
    """One sentence telling the user how to install a missing tool."""
    if IS_MACOS:
        return "Reinstall Audiobook Maker with Homebrew."
    packages = _LINUX_PACKAGES.get(tool_name)
    if packages is None:
        return f"Install {tool_name} and make sure it is on your PATH."
    for index, (manager, template) in enumerate(_LINUX_MANAGERS):
        if shutil.which(manager):
            return f"Install it with: {template.format(packages[index])}"
    return f"Install the {packages[0]} package with your distribution's package manager."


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
    """Move a file to the Bin. Returns technical error details, or "" on success."""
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
        # Finder can report an AppleScript error after moving the file, so
        # check whether the original actually remains.
        if not path.exists():
            return ""
        return result.stderr.strip() or result.stdout.strip() or "Finder did not move the file."

    errors = []
    for command in (["gio", "trash"], ["trash-put"]):
        if shutil.which(command[0]) is None:
            continue
        result = subprocess.run([*command, str(path)], text=True, capture_output=True)
        if not path.exists():
            return ""
        errors.append(result.stderr.strip() or f"{command[0]} did not move the file.")
    try:
        _freedesktop_trash(path)
    except Exception as error:
        errors.append(str(error))
    if not path.exists():
        return ""
    return " ".join(errors) or "The file could not be moved to the Trash."


# ----- notifications and sounds ---------------------------------------------


def notifications_label() -> str:
    return "macOS notifications" if IS_MACOS else "Desktop notifications"


def notification_command(message: str, failed: bool = False) -> Optional[list[str]]:
    """Command that shows a desktop notification titled Audiobook Maker, if available."""
    if IS_MACOS:
        return [
            "/usr/bin/osascript",
            "-e",
            "on run argv",
            "-e",
            'display notification (item 1 of argv) with title "Audiobook Maker"',
            "-e",
            "end run",
            message,
        ]
    notify = shutil.which("notify-send")
    if notify is None:
        return None
    urgency = "critical" if failed else "normal"
    return [notify, "--app-name=Audiobook Maker", "-u", urgency, "Audiobook Maker", message]


def completion_sound_command(failed: bool = False) -> Optional[list[str]]:
    """Command that plays the system's success or failure sound, if available."""
    if IS_MACOS:
        sound = Path("/System/Library/Sounds") / ("Basso.aiff" if failed else "Glass.aiff")
        return ["/usr/bin/afplay", str(sound)]

    event = "dialog-error" if failed else "complete"
    canberra = shutil.which("canberra-gtk-play")
    if canberra:
        return [canberra, "-i", event]
    sound = FREEDESKTOP_SOUNDS / f"{event}.oga"
    for player in ("pw-play", "paplay"):
        path = shutil.which(player)
        if path and sound.is_file():
            return [path, str(sound)]
    return None
