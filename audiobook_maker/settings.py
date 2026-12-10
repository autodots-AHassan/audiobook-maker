import json
import tempfile
from dataclasses import fields
from datetime import datetime
from pathlib import Path
from typing import Optional

from .common import (
    DEFAULT_BITRATE,
    DEFAULT_RATE,
    DEFAULT_VOICE,
    MAX_SPEECH_RATE,
    MIN_SPEECH_RATE,
    SETTINGS_PATH,
    Settings,
    say,
)
from .system import list_voices, notifications_label
from .terminal import GoBack, Selection, choose, read_text

VERBOSITY_LEVELS = ("quiet", "standard", "detailed")
FEEDBACK_LABELS = {
    "spoken_prompts": "Spoken prompts",
    "spoken_progress": "Spoken progress",
    "spoken_completion": "Spoken completion",
    "completion_sound": "Completion sound",
    "notifications": notifications_label(),
}
SETTING_LABELS = {
    "project_dir": "Project folder",
    "voice": "Narration voice",
    "rate": "Reading speed",
    "bitrate": "MP3 quality",
    "output_format": "Output format",
    "original_action": "Original files",
    "verbosity": "Amount of progress detail",
    **FEEDBACK_LABELS,
}


def get_installed_voices() -> list[str]:
    return [identifier for identifier, _label in list_voices()]


def choose_installed_voice(current_voice: Optional[str] = None) -> str:
    return choose("Narration voice", [(identifier, label) for identifier, label in list_voices()],
                  selected=current_voice, searchable=True)


def check_voice(voice: str) -> str:
    if voice in get_installed_voices():
        return voice
    say(f"{voice} is unavailable. Choose another voice.")
    return choose_installed_voice()


def _valid_rate(value: object) -> int:
    message = f"Enter a whole number from {MIN_SPEECH_RATE} to {MAX_SPEECH_RATE}."
    try:
        rate = int(value)
    except (TypeError, ValueError) as error:
        raise ValueError(message) from error
    if not MIN_SPEECH_RATE <= rate <= MAX_SPEECH_RATE:
        raise ValueError(message)
    return rate


def _corrupt_settings_backup_path() -> Path:
    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    candidate = SETTINGS_PATH.with_name(f"{SETTINGS_PATH.name}.corrupt-{timestamp}")
    counter = 2
    while candidate.exists():
        candidate = SETTINGS_PATH.with_name(f"{SETTINGS_PATH.name}.corrupt-{timestamp}-{counter}")
        counter += 1
    return candidate


def load_settings(*, read_only: bool = False) -> Settings:
    try:
        contents = SETTINGS_PATH.read_text(encoding="utf-8")
    except FileNotFoundError:
        return Settings()
    except UnicodeError:
        contents = ""
    except OSError as error:
        raise RuntimeError("Could not open your settings. Check access to the settings folder.") from error

    try:
        data = json.loads(contents)
        if not isinstance(data, dict):
            raise ValueError("Settings must be a JSON object.")
        defaults = Settings()
        feedback = {
            key: data[key] if type(data.get(key)) is bool else getattr(defaults, key)
            for key in FEEDBACK_LABELS
        }
        verbosity = data.get("verbosity")
        if verbosity not in VERBOSITY_LEVELS:
            verbosity = defaults.verbosity
        original_action = data.get("original_action")
        if original_action not in {"keep", "archive", "trash"}:
            original_action = None

        output_format = data.get("output_format")
        if output_format not in {"mp3", "m4b", "both"}:
            output_format = None

        bitrate = int(data.get("bitrate", DEFAULT_BITRATE))
        if bitrate not in {128, 192, 256, 320}:
            bitrate = DEFAULT_BITRATE

        project_dir_value = data.get("project_dir")
        project_dir = (
            Path(project_dir_value).expanduser()
            if isinstance(project_dir_value, str) and project_dir_value.strip()
            else None
        )

        return Settings(
            voice=str(data.get("voice", DEFAULT_VOICE)),
            rate=_valid_rate(data.get("rate", DEFAULT_RATE)),
            bitrate=bitrate,
            output_format=output_format,
            original_action=original_action,
            project_dir=project_dir,
            verbosity=verbosity,
            **feedback,
        )
    except (ValueError, TypeError):
        if read_only:
            raise RuntimeError("Your saved settings could not be read. Open audiobook --settings to recover them.")

        backup_path = _corrupt_settings_backup_path()
        try:
            SETTINGS_PATH.replace(backup_path)
            say(
                "Your settings could not be read. The previous file was preserved. "
                "You can set your preferences again."
            )
        except OSError as backup_error:
            raise RuntimeError(
                "Your settings could not be read or backed up. "
                "Check that Audiobook Maker can access its settings folder."
            ) from backup_error
        return Settings()


def save_settings(settings: Settings) -> None:
    SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    values = {field.name: getattr(settings, field.name) for field in fields(settings)}
    values["rate"] = _valid_rate(settings.rate)
    if settings.project_dir is not None:
        values["project_dir"] = str(settings.project_dir)
    payload = json.dumps(values, indent=2) + "\n"

    temporary_path: Optional[Path] = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=SETTINGS_PATH.parent,
            prefix=f".{SETTINGS_PATH.name}.",
            suffix=".tmp",
            delete=False,
        ) as temporary_file:
            temporary_file.write(payload)
            temporary_file.flush()
            temporary_path = Path(temporary_file.name)
        temporary_path.replace(SETTINGS_PATH)
    finally:
        if temporary_path is not None and temporary_path.exists():
            temporary_path.unlink()


OUTPUT_CHOICES = [
    ("m4b", "One M4B with chapters"),
    ("mp3", "One MP3 per chapter"),
    ("both", "M4B and MP3"),
]
ORIGINAL_CHOICES = [
    ("keep", "Keep in place"),
    ("archive", "Move to Converted Originals"),
    ("trash", "Move to the Bin"),
]
SETTINGS_GROUPS = {
    "Books and audio": ("project_dir", "output_format", "original_action", "voice", "rate", "bitrate"),
    "Feedback and announcements": ("verbosity", *FEEDBACK_LABELS),
}


def output_format_description(value: Optional[str]) -> str:
    return dict(OUTPUT_CHOICES).get(value, "Choose a format")


def original_action_description(value: Optional[str]) -> str:
    return dict(ORIGINAL_CHOICES).get(value, "Choose what to do")


def choose_run_original_action(default_action: str) -> str:
    return choose("Original books after conversion",
                  [*ORIGINAL_CHOICES, ("ask", "Ask after each book")], selected=default_action)


def choose_book_original_action(book_name: str) -> tuple[str, bool]:
    state = Selection("keep")
    while True:
        action = choose(f"Original file for {book_name}", ORIGINAL_CHOICES, state=state)
        try:
            apply = choose("Apply this choice", [(False, "This book only"), (True, "All remaining books")])
            return action, apply
        except GoBack:
            continue


def choose_project_dir(current_dir: Optional[Path] = None) -> Path:
    default_dir = current_dir or (Path.home() / "Audiobook Maker")
    display = friendly_path(default_dir)
    while True:
        answer = read_text(f"Enter a folder path, or press Return for {display}.")
        path = Path(answer).expanduser().absolute() if answer else default_dir
        if path.exists() and not path.is_dir():
            say("That path is a file. Choose a folder.")
            continue
        try:
            path.mkdir(parents=True, exist_ok=True)
        except OSError:
            say("That folder could not be opened or created. Choose a different folder.")
            continue
        return path


def friendly_path(path: Path) -> str:
    if path.is_relative_to(Path.home()):
        return str(Path("~") / path.relative_to(Path.home()))
    return str(path)


def _choose_setting(key: str, settings: Settings):
    current = getattr(settings, key)
    if key == "project_dir":
        return choose_project_dir(current)
    if key == "voice":
        return choose_installed_voice(current)
    if key == "rate":
        answer = read_text(
            f"Reading speed in words per minute, {MIN_SPEECH_RATE} to {MAX_SPEECH_RATE}. "
            f"Return keeps {current}.",
            validate=_valid_rate,
        )
        return int(answer) if answer else current
    if key == "output_format":
        choices = OUTPUT_CHOICES
    elif key == "original_action":
        choices = ORIGINAL_CHOICES
    elif key == "bitrate":
        choices = [(rate, f"{rate} kilobits per second") for rate in (128, 192, 256, 320)]
    elif key == "verbosity":
        choices = [(level, level.title()) for level in VERBOSITY_LEVELS]
    else:
        choices = [(False, "Off"), (True, "On")]
    return choose(SETTING_LABELS[key], choices, selected=current)


def setting_description(key: str, settings: Settings) -> str:
    value = getattr(settings, key)
    if key == "project_dir":
        if value is None:
            return "Choose a folder"
        location = friendly_path(value)
        return location if value.is_dir() else f"{location} is missing"
    if key == "output_format":
        return output_format_description(value)
    if key == "original_action":
        return original_action_description(value)
    if key in FEEDBACK_LABELS:
        return "On" if value else "Off"
    if key == "rate":
        return f"{value} words per minute"
    if key == "bitrate":
        return f"{value} kilobits per second"
    if key == "verbosity":
        return value.title()
    return str(value)


WEB_SETTINGS_NAME = "web-settings.json"


def web_settings_path() -> Path:
    """Saved options for audiobook-web, beside the app's settings file."""
    return SETTINGS_PATH.parent / WEB_SETTINGS_NAME


def settings_files() -> list[Path]:
    """The settings files and any preserved damaged copies of the main one."""
    candidates = [
        SETTINGS_PATH,
        *SETTINGS_PATH.parent.glob(f"{SETTINGS_PATH.name}.corrupt-*"),
        web_settings_path(),
    ]
    return [path for path in candidates if path.is_file()]


def forget_settings() -> list[Path]:
    """Delete saved settings, keeping books, audiobooks, and reports. Returns what was removed."""
    removed = settings_files()
    for path in removed:
        path.unlink()
    try:
        SETTINGS_PATH.parent.rmdir()  # only succeeds when nothing else is stored there
    except OSError:
        pass
    return removed


def reset_settings(settings: Settings, key: str) -> bool:
    defaults = Settings()
    names = SETTING_LABELS if key == "all" else (key,)
    changed = False
    for name in names:
        default = getattr(defaults, name)
        if getattr(settings, name) != default:
            setattr(settings, name, default)
            changed = True
    if changed:
        save_settings(settings)
    return changed


def prepare_settings(settings: Settings) -> None:
    if settings.project_dir is not None and not settings.project_dir.is_dir():
        say("Your saved project folder is unavailable. Choose a folder to continue.")
        settings.project_dir = choose_project_dir()
        save_settings(settings)
    keys = ("project_dir", "output_format", "original_action")
    pending = [name for name in keys if getattr(settings, name) is None]
    index = 0
    while index < len(pending):
        name = pending[index]
        try:
            value = _choose_setting(name, settings)
        except GoBack:
            if index == 0:
                raise
            index -= 1
            continue
        setattr(settings, name, value)
        save_settings(settings)
        index += 1


def change_settings(settings: Settings) -> None:
    groups = Selection()
    positions = {group: Selection() for group in SETTINGS_GROUPS}
    reset_position = Selection()
    saved = False
    while True:
        try:
            group = choose("Settings", [(group, group) for group in SETTINGS_GROUPS] +
                           [("reset", "Reset settings")], state=groups)
        except GoBack:
            if saved:
                say("Settings saved")
            return
        if group == "reset":
            if _reset_menu(settings, reset_position):
                saved = True
            continue
        while True:
            choices = [(key, f"{SETTING_LABELS[key]}. {setting_description(key, settings)}")
                       for key in SETTINGS_GROUPS[group]]
            try:
                key = choose(group, choices, state=positions[group])
            except GoBack:
                break
            try:
                value = _choose_setting(key, settings)
                if value != getattr(settings, key):
                    setattr(settings, key, value)
                    save_settings(settings)
                    saved = True
            except GoBack:
                continue


def _reset_menu(settings: Settings, position: Selection[str]) -> bool:
    choices = [("all", "All settings"), *SETTING_LABELS.items()]
    saved = False
    while True:
        try:
            key = choose("Reset settings", choices, state=position)
        except GoBack:
            return saved
        label = "all settings" if key == "all" else SETTING_LABELS[key].lower()
        try:
            if confirm(f"Reset {label}?", yes="Reset", no="Keep current settings"):
                if reset_settings(settings, key):
                    say("Settings reset.")
                    saved = True
        except GoBack:
            continue


def confirm(prompt: str, *, default: bool = False, yes: str = "Yes", no: str = "No") -> bool:
    return choose(prompt, [(False, no), (True, yes)], selected=default)


def choose_title(source_path: Path, suggested_title: str) -> str:
    return read_text(f"Enter a title, or press Return for {suggested_title}.") or suggested_title


def choose_author(source_path: Path, suggested_author: Optional[str], run_authors: list[str]) -> str:
    authors = list(dict.fromkeys([name for name in [suggested_author, *run_authors] if name]))
    if authors:
        state = Selection(authors[0])
        while True:
            author = choose("Author", [(name, name) for name in authors] +
                            [(None, "Enter a different author")], state=state)
            if author is not None:
                return author
            try:
                return read_text("Enter the author's name.") or (suggested_author or "Unknown Author")
            except GoBack:
                continue
    return read_text("Enter the author's name, or press Return for Unknown Author.") or "Unknown Author"
