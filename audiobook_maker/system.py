"""Operating-system integration: data folders, voices, speech, Trash, sounds, notifications.

Audiobook Maker runs on macOS, with macOS voices through the native speech
API or ``say``, and on Linux, with Piper neural voices when Piper is installed
and eSpeak NG voices otherwise. Everything that differs between platforms
lives here, so the rest of the package stays platform neutral. This module
imports nothing from the package.
"""

import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Optional
from urllib.parse import quote

IS_MACOS = sys.platform == "darwin"

MACOS_DEFAULT_VOICE = "Daniel (Enhanced)"
ESPEAK_DEFAULT_VOICE = "en-us"
MACOS_DEFAULT_RATE = 325
ESPEAK_DEFAULT_RATE = 200
# Piper has no words-per-minute setting. Its voices speak at roughly this rate,
# so a chosen rate becomes a length scale relative to it.
PIPER_NATURAL_RATE = 185
PIPER_PREFERRED_VOICES = ("en_US-lessac-medium", "en_GB-alan-medium", "en_US-ryan-medium")
PIPER_SUGGESTED_VOICE = "en_US-lessac-medium"
ENGINES = ("macos", "piper", "espeak")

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
    """Return "macos", "piper" or "espeak".

    macOS is used when the ``say`` command exists. Otherwise Piper is used when
    it is installed with at least one voice, and eSpeak NG when ``espeak-ng``
    exists. Set AUDIOBOOK_MAKER_SPEECH_ENGINE to choose explicitly.
    """
    chosen = os.environ.get("AUDIOBOOK_MAKER_SPEECH_ENGINE", "").strip().lower()
    if chosen in ENGINES:
        return chosen
    if shutil.which("say") is not None:
        return "macos"
    if piper_installed() and get_piper_voices():
        return "piper"
    if shutil.which("espeak-ng") is not None:
        return "espeak"
    return "macos"


def speech_engine_name() -> str:
    return {"espeak": "eSpeak NG", "piper": "Piper"}.get(speech_engine(), "macOS")


def default_voice() -> str:
    engine = speech_engine()
    if engine == "piper":
        voices = [identifier for identifier, _label in get_piper_voices()]
        for wanted in PIPER_PREFERRED_VOICES:
            if wanted in voices:
                return wanted
        return voices[0] if voices else PIPER_SUGGESTED_VOICE
    return ESPEAK_DEFAULT_VOICE if engine == "espeak" else MACOS_DEFAULT_VOICE


def default_rate() -> int:
    return {"espeak": ESPEAK_DEFAULT_RATE, "piper": PIPER_NATURAL_RATE}.get(
        speech_engine(), MACOS_DEFAULT_RATE
    )


# ----- Piper ----------------------------------------------------------------


@lru_cache(maxsize=None)
def piper_installed() -> bool:
    """True when the piper-tts package is importable by this Python."""
    try:
        return importlib.util.find_spec("piper") is not None
    except (ImportError, ValueError):
        return False


def piper_command() -> list[str]:
    # Run Piper as its own process with this Python, so it works inside a
    # pipx or virtual environment without being on PATH.
    return [sys.executable, "-m", "piper"]


def piper_voices_dir() -> Path:
    """Folder for downloaded Piper voices. AUDIOBOOK_MAKER_PIPER_VOICES overrides it."""
    chosen = os.environ.get("AUDIOBOOK_MAKER_PIPER_VOICES", "").strip()
    if chosen:
        return Path(chosen).expanduser()
    if IS_MACOS:
        return application_data_dir() / "Piper Voices"
    data_home = os.environ.get("XDG_DATA_HOME", "").strip()
    base = Path(data_home) if data_home else Path.home() / ".local" / "share"
    return base / "audiobook-maker" / "piper-voices"


def web_data_dir() -> Path:
    """Default folder for the web interface's uploads and finished audiobooks."""
    if IS_MACOS:
        return application_data_dir() / "Web"
    data_home = os.environ.get("XDG_DATA_HOME", "").strip()
    base = Path(data_home) if data_home else Path.home() / ".local" / "share"
    return base / "audiobook-maker" / "web"


def piper_model_path(voice: str) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", voice) or voice.startswith("."):
        raise RuntimeError(f'"{voice}" is not a Piper voice name.')
    return piper_voices_dir() / f"{voice}.onnx"


def piper_length_scale(rate: int) -> float:
    """Piper length scale for a words-per-minute rate (larger is slower)."""
    return PIPER_NATURAL_RATE / max(int(rate), 1)


def get_piper_voices() -> list[tuple[str, str]]:
    """Return (identifier, display name) for each downloaded Piper voice."""
    folder = piper_voices_dir()
    if not folder.is_dir():
        return []
    voices: list[tuple[str, str]] = []
    for model in sorted(folder.glob("*.onnx")):
        config = model.with_name(f"{model.name}.json")
        if not config.is_file():
            continue
        try:
            data = json.loads(config.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        language = data.get("language") or {}
        name = str(data.get("dataset") or model.stem).replace("_", " ").title()
        where = ", ".join(
            part
            for part in (language.get("name_english"), language.get("country_english"))
            if part
        )
        quality = (data.get("audio") or {}).get("quality")
        label = name + (f" ({where})" if where else "")
        if quality:
            label += f", {quality} quality"
        voices.append((model.stem, label))
    return voices


def piper_download_command(voices: list[str]) -> list[str]:
    """Command that downloads Piper voices, or lists them all when ``voices`` is empty."""
    return [
        sys.executable,
        "-m",
        "piper.download_voices",
        "--data-dir",
        str(piper_voices_dir()),
        *voices,
    ]


def narrator_label(voice: str) -> str:
    return f"{speech_engine_name()} {voice}"


def check_speech_engine() -> None:
    engine = speech_engine()
    if engine == "piper":
        if not piper_installed():
            raise RuntimeError(f"The Piper voice engine is missing. {install_hint('piper')}")
        if not get_piper_voices():
            raise RuntimeError(
                "No Piper voices are installed. Download one with: "
                f"audiobook --download-voice {PIPER_SUGGESTED_VOICE}"
            )
        return
    if engine == "espeak":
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
    engine = speech_engine()
    if engine == "piper":
        voices = [(ident, f"{name} ({ident})") for ident, name in get_piper_voices()]
        preferred = PIPER_PREFERRED_VOICES
    elif engine == "espeak":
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


def speak_command(message: str, voice: Optional[str] = None) -> Optional[list[str]]:
    """Command that speaks a short message aloud, or None when nothing can.

    Spoken prompts need to start instantly, so with Piper they use eSpeak NG
    or Speech Dispatcher when either is installed.
    """
    engine = speech_engine()
    if engine == "piper":
        if shutil.which("espeak-ng"):
            return ["espeak-ng", "--", message]
        if shutil.which("spd-say"):
            return ["spd-say", "--wait", "--", message]
        return None
    if engine == "espeak":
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
    if tool_name == "piper":
        return (
            "Install it into Audiobook Maker's environment with: "
            "pipx inject audiobook-maker piper-tts"
        )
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
