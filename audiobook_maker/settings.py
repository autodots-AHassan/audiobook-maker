import json
import subprocess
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
from .notifications import PROMPT_OVERRIDE, PROMPT_SETTINGS, Speech

VERBOSITY_LEVELS = ("quiet", "standard", "detailed")
FEEDBACK_LABELS = {
    "spoken_prompts": "Spoken prompts",
    "spoken_progress": "Spoken progress",
    "spoken_completion": "Spoken completion",
    "completion_sound": "Completion sound",
    "notifications": "macOS notifications",
}
SETTING_LABELS = {
    "project_dir": "Project folder",
    "voice": "Narration voice",
    "rate": "Speech rate",
    "bitrate": "MP3 bitrate",
    "output_format": "Output format",
    "original_action": "Original files",
    "verbosity": "Verbosity",
    **FEEDBACK_LABELS,
}


class QuitRequested(Exception):
    pass


class GoBack(Exception):
    pass


def get_installed_voices() -> list[str]:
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

    if not voices:
        raise RuntimeError("No usable macOS speech voices were found.")

    return voices


def choose_installed_voice(current_voice: Optional[str] = None) -> str:
    voices = get_installed_voices()

    if current_voice and current_voice not in voices:
        say(f'The saved voice "{current_voice}" is not available on this Mac.')

    return str(_choose_numbered_option(
        "Voices available on this Mac.",
        [(str(number), voice, voice) for number, voice in enumerate(voices, start=1)],
        "Enter a voice number.",
        "Choose a number from the list.",
    ))


def check_voice(voice: str) -> str:
    voices = get_installed_voices()
    if voice in voices:
        return voice
    return choose_installed_voice(voice)


def _valid_rate(value: object) -> int:
    rate = int(value)
    if not MIN_SPEECH_RATE <= rate <= MAX_SPEECH_RATE:
        raise ValueError(f"Speech rate must be between {MIN_SPEECH_RATE} and {MAX_SPEECH_RATE}.")
    return rate


def _corrupt_settings_backup_path() -> Path:
    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    candidate = SETTINGS_PATH.with_name(f"{SETTINGS_PATH.name}.corrupt-{timestamp}")
    counter = 2
    while candidate.exists():
        candidate = SETTINGS_PATH.with_name(f"{SETTINGS_PATH.name}.corrupt-{timestamp}-{counter}")
        counter += 1
    return candidate


def load_settings() -> Settings:
    if not SETTINGS_PATH.exists():
        return Settings()

    try:
        data = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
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
    except (OSError, ValueError, TypeError, json.JSONDecodeError) as error:
        backup_path = _corrupt_settings_backup_path()
        try:
            SETTINGS_PATH.replace(backup_path)
            say(
                f"Settings could not be read and were preserved as {backup_path.name}. "
                f"Using defaults. Details: {error}"
            )
        except OSError as backup_error:
            say(
                "Settings could not be read. Using defaults. "
                f"The damaged file could not be preserved: {backup_error}"
            )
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


def output_format_description(output_format: Optional[str]) -> str:
    descriptions = {
        "mp3": "MP3 chapters",
        "m4b": "Chapterised M4B",
        "both": "Both MP3 chapters and M4B",
    }
    return descriptions.get(output_format, "Not chosen yet")


def _choose_numbered_option(
    introduction: str,
    options: list[tuple[str, str, object]],
    prompt: str,
    invalid_message: str,
    *,
    default: object = None,
    allow_default: bool = False,
    allow_back: bool = True,
) -> object:
    """Speak a numbered menu and return the selected value."""
    choices = {number: value for number, _label, value in options}

    while True:
        lines = [introduction, *(f"{number}. {label}" for number, label, _ in options)]
        shortcuts = "Type r to repeat or q to quit."
        if allow_back:
            shortcuts = "Type b to go back, r to repeat, or q to quit."
        choice = ask("\n".join([*lines, prompt, shortcuts])).lower()
        if choice == "q":
            raise QuitRequested
        if choice == "b" and allow_back:
            raise GoBack
        if choice == "r":
            continue
        if allow_default and choice == "":
            return default
        if choice in choices:
            return choices[choice]

        say(invalid_message)


def choose_output_format() -> str:
    return str(
        _choose_numbered_option(
            "Choose the audiobook output format.",
            [
                ("1", "MP3 chapters.", "mp3"),
                ("2", "Chapterised M4B.", "m4b"),
                ("3", "Both MP3 chapters and M4B.", "both"),
            ],
            "Choose a number.",
            "Choose a number from the list.",
        )
    )


def original_action_description(action: Optional[str]) -> str:
    descriptions = {
        "keep": "Keep the original in Books to Convert",
        "archive": "Move the original to Converted Originals",
        "trash": "Move the original to the Bin",
    }
    return descriptions.get(action, "Not chosen yet")


def choose_original_action() -> str:
    return str(
        _choose_numbered_option(
            "After a book converts successfully, what should normally happen to its original file?",
            [
                ("1", "Keep it in Books to Convert.", "keep"),
                ("2", "Move it to Converted Originals. Recommended.", "archive"),
                ("3", "Move it to the Bin.", "trash"),
            ],
            "Choose a number.",
            "Choose a number from the list.",
        )
    )


def choose_run_original_action(default_action: str) -> str:
    return str(
        _choose_numbered_option(
            "What should happen to original books after successful conversion during this run?",
            [
                ("1", "Keep every successful original in Books to Convert for this run.", "keep"),
                (
                    "2",
                    "Move every successful original to Converted Originals for this run.",
                    "archive",
                ),
                ("3", "Move every successful original to the Bin for this run.", "trash"),
                ("4", "Ask me after each successful book.", "ask"),
            ],
            f"Choose a number or press Enter to use: {original_action_description(default_action)}.",
            "Choose a number from the list.",
            default=default_action,
            allow_default=True,
        )
    )


def choose_book_original_action(book_name: str) -> tuple[str, bool]:
    result = _choose_numbered_option(
        f"What should happen to the original file for {book_name}?",
        [
            ("1", "Keep this original in Books to Convert.", ("keep", False)),
            ("2", "Move this original to Converted Originals.", ("archive", False)),
            ("3", "Move this original to the Bin.", ("trash", False)),
            (
                "4",
                "Keep this and all remaining successful originals in Books to Convert.",
                ("keep", True),
            ),
            (
                "5",
                "Move this and all remaining successful originals to Converted Originals.",
                ("archive", True),
            ),
            ("6", "Move this and all remaining successful originals to the Bin.", ("trash", True)),
        ],
        "Choose a number.",
        "Choose a number from 1 to 6.",
    )
    if not isinstance(result, tuple):
        raise RuntimeError("Unexpected original-file action selection.")
    return result


def ask(prompt: str) -> str:
    say(prompt)
    settings = PROMPT_SETTINGS.get()
    override = PROMPT_OVERRIDE.get()
    spoken = override if override is not None else settings is not None and settings.spoken_prompts
    with Speech() as speech:
        if spoken:
            speech.start(prompt)
        return input().strip()


def choose_project_dir(current_dir: Optional[Path] = None) -> Path:
    default_dir = current_dir or (Path.home() / "Audiobook Maker")
    answer = ask(f"Enter a folder path, or press Enter to use {default_dir}.")
    return Path(answer).expanduser() if answer else default_dir


def _choose_setting(key: str, settings: Settings) -> object:
    current = getattr(settings, key)
    if key == "project_dir":
        return choose_project_dir(current)
    if key == "voice":
        return choose_installed_voice()
    if key == "output_format":
        return choose_output_format()
    if key == "original_action":
        return choose_original_action()
    if key == "rate":
        while True:
            answer = ask(
                f"Enter a speech rate from {MIN_SPEECH_RATE} to {MAX_SPEECH_RATE}, "
                f"or press Enter to keep {current}. Type b to go back, r to repeat, or q to quit."
            ).lower()
            if answer == "b":
                raise GoBack
            if answer == "q":
                raise QuitRequested
            if answer == "r":
                continue
            try:
                return _valid_rate(answer) if answer else current
            except ValueError:
                say("Enter a whole number within the stated range.")
    if key == "bitrate":
        choices = [(str(i), f"{rate} kbps", rate) for i, rate in enumerate((128, 192, 256, 320), 1)]
    elif key == "verbosity":
        choices = [(str(i), level.title(), level) for i, level in enumerate(VERBOSITY_LEVELS, 1)]
    else:
        choices = [("1", "On", True), ("2", "Off", False)]
    return _choose_numbered_option(
        SETTING_LABELS[key], choices, "Choose a number or press Enter to keep the current value.",
        "Choose a number from the list.", default=current, allow_default=True,
    )


def setting_description(key: str, settings: Settings) -> str:
    value = getattr(settings, key)
    if key == "output_format":
        return output_format_description(value)
    if key == "original_action":
        return original_action_description(value)
    if key in FEEDBACK_LABELS:
        return "On" if value else "Off"
    return str(value) if value is not None else "Not chosen yet"


def reset_settings(settings: Settings, key: str) -> None:
    defaults = Settings()
    for name in SETTING_LABELS if key == "all" else (key,):
        setattr(settings, name, getattr(defaults, name))
    save_settings(settings)


def confirm_settings(settings: Settings) -> Settings:
    while True:
        result = _choose_numbered_option(
            "Audiobook Maker settings.",
            [("1", "Start conversion.", "start"), ("2", "Change settings.", "change")],
            "Press Enter to start conversion.",
            "Choose 1 or 2.", default="start", allow_default=True, allow_back=False,
        )
        if result == "change":
            change_settings(settings)
            continue
        try:
            for name in ("project_dir", "output_format", "original_action"):
                if getattr(settings, name) is None:
                    setattr(settings, name, _choose_setting(name, settings))
                    save_settings(settings)
        except GoBack:
            continue
        return settings


def change_settings(settings: Settings) -> Settings:
    while True:
        choices = [
            (str(i), f"{label}. Current value: {setting_description(key, settings)}.", key)
            for i, (key, label) in enumerate(SETTING_LABELS.items(), 1)
        ]
        choices.append((str(len(choices) + 1), "Reset settings.", "reset"))
        try:
            key = _choose_numbered_option(
                "Change settings.", choices, "Choose a setting.", "Choose a number from the list.",
            )
        except GoBack:
            return settings
        try:
            if key == "reset":
                reset_options = [(number, SETTING_LABELS[name], name) for number, _, name in choices[:-1]]
                reset_options.append((choices[-1][0], "All settings.", "all"))
                selected = _choose_numbered_option(
                    "Reset settings.", reset_options, "Choose what to reset.",
                    "Choose a number from the list.",
                )
                if confirm("Restore the default settings?", default=False):
                    reset_settings(settings, selected)
            else:
                setattr(settings, key, _choose_setting(key, settings))
                save_settings(settings)
        except GoBack:
            continue


def confirm(prompt: str, *, default: Optional[bool] = None) -> bool:
    instruction = "Type y or yes, n or no, b to go back, r to repeat, or q to cancel."
    if default is not None:
        instruction += f" Press Enter for {'yes' if default else 'no'}."
    while True:
        answer = ask(f"{prompt} {instruction}").lower()
        if not answer and default is not None:
            return default
        if answer in {"y", "yes"}:
            return True
        if answer in {"n", "no"}:
            return False
        if answer == "b":
            raise GoBack
        if answer == "q":
            raise QuitRequested
        if answer != "r":
            say("Enter one of the choices given.")


def choose_title(source_path: Path, suggested_title: str) -> str:
    return ask(f"Enter the title for {source_path.name}, or press Enter for {suggested_title}.") or suggested_title


def choose_author(source_path: Path, suggested_author: Optional[str], run_authors: list[str]) -> str:
    alternatives = [name for name in run_authors if name != suggested_author]
    if alternatives:
        choices = [("1", "Enter a name.", None)]
        choices.extend((str(i), name, name) for i, name in enumerate(alternatives, 2))
        try:
            author = _choose_numbered_option(
                "Choose an author.", choices,
                f"Press Enter for {suggested_author}." if suggested_author else "Choose a number.",
                "Choose a number from the list.", default=suggested_author,
                allow_default=suggested_author is not None,
            )
        except GoBack:
            author = None
    else:
        author = None
    while not author:
        if suggested_author:
            answer = ask(f"Enter the author, or press Enter for {suggested_author}.")
            author = answer or suggested_author
        else:
            author = ask(f"Enter the author for {source_path.name}.")
    if author in run_authors:
        run_authors.remove(author)
    run_authors.append(author)
    return author
