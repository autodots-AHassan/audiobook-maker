import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_settings_menus import feed_keys

from audiobook_maker import cli, notifications, pipeline, settings, system, terminal
from audiobook_maker.chapters import review_front_matter
from audiobook_maker.common import Section, Settings
from audiobook_maker.terminal import Key


@pytest.mark.parametrize("feature", [None, "notifications", "completion_sound", "spoken_completion", "all"])
def test_completion_channels_are_independent(monkeypatch, feature):
    commands = []
    monkeypatch.setattr(notifications, "_play", commands.append)
    choices = {
        "notifications": feature in {"notifications", "all"},
        "completion_sound": feature in {"completion_sound", "all"},
        "spoken_completion": feature in {"spoken_completion", "all"},
    }
    notifications.notify_run_complete(2, 1, Settings(**choices))
    # Commands follow the detected platform; unavailable tools are skipped.
    message = notifications.run_summary(2, 1)
    expected = {
        "notifications": system.notification_command(message, failed=True),
        "completion_sound": system.completion_sound_command(failed=True),
        "spoken_completion": system.speak_command(message),
    }
    assert commands == [
        command for name, command in expected.items() if choices[name] and command is not None
    ]
    if system.IS_MACOS:
        executables = {"notifications": "osascript", "completion_sound": "afplay", "spoken_completion": "say"}
        assert [command[0].rsplit("/", 1)[1] for command in commands] == [
            executable for name, executable in executables.items() if choices[name]
        ]
        if choices["notifications"]:
            assert "sound name" not in " ".join(commands[0])
        if choices["completion_sound"]:
            assert any(command[-1].endswith("Basso.aiff") for command in commands)


@pytest.mark.parametrize(
    "level,text_visible", [("quiet", False), ("standard", True), ("detailed", True)],
)
def test_weighted_progress_and_throttled_speech(monkeypatch, capsys, level, text_visible):
    tracks = [SimpleNamespace(track_number=i, word_total=words, existing_mp3_file=None)
              for i, words in enumerate((40, 25, 20, 15), 1)]
    clock = iter((0, 6, 31, 32, 63))
    monkeypatch.setattr(pipeline, "monotonic", lambda: next(clock))
    spoken = []
    progress = pipeline.TrackProgress(
        tracks, False, Settings(verbosity=level, spoken_progress=True),
        SimpleNamespace(start=spoken.append),
    )
    for track in tracks:
        progress.completed(track)
    output = capsys.readouterr().out
    assert ("40% of chapter audio is ready" in output) is text_visible
    assert ("65% of chapter audio is ready" in output) is text_visible
    assert ("100% of chapter audio is ready" in output) is text_visible
    assert "85% of chapter audio is ready" not in output
    assert len(spoken) == 1
    assert "65% of chapter audio is ready" in spoken[0] and "left to record" in spoken[0]


def test_new_preferences_load_save_reset_and_preserve_legacy_data(tmp_path, monkeypatch):
    path = tmp_path / "settings.json"
    path.write_text('{"voice": "Samantha", "output_format": "both"}')
    monkeypatch.setattr(settings, "SETTINGS_PATH", path)
    saved = settings.load_settings()
    assert saved.voice == "Samantha" and saved.output_format == "both"
    assert saved.verbosity == "standard" and not saved.spoken_completion
    saved.verbosity = "detailed"
    saved.spoken_prompts = saved.spoken_progress = saved.spoken_completion = saved.completion_sound = True
    saved.notifications = False
    settings.save_settings(saved)
    assert settings.load_settings() == saved
    settings.reset_settings(saved, "verbosity")
    assert settings.load_settings().verbosity == "standard"
    assert settings.load_settings().spoken_prompts
    assert json.loads(path.read_text())["voice"] == "Samantha"
    settings.reset_settings(saved, "all")
    assert settings.load_settings() == Settings()


def test_cli_feedback_overrides_show_effective_settings_only(tmp_path, monkeypatch, capsys):
    path = tmp_path / "settings.json"
    path.write_text('{"verbosity": "detailed", "spoken_completion": true}')
    monkeypatch.setattr(settings, "SETTINGS_PATH", path)
    monkeypatch.setattr("sys.argv", [
        "audiobook", "--show-settings", "--verbosity", "quiet", "--spoken-completion", "off",
    ])
    assert cli.main() == 0
    output = capsys.readouterr().out
    assert "Amount of progress detail: Quiet" in output
    assert "Spoken completion: Off" in output
    assert settings.load_settings().verbosity == "detailed"
    assert settings.load_settings().spoken_completion


def test_front_matter_can_revisit_answers(monkeypatch, capsys):
    first, second = Section("Dedication", "For everyone."), Section("Preface", "Some notes.")
    feed_keys(monkeypatch, [Key.ENTER, Key.ESCAPE, Key.UP, Key.ENTER, Key.ENTER])
    decisions = [True, True]
    review_front_matter([first, second], decisions)
    assert decisions == [False, True]
    assert capsys.readouterr().out.count("Dedication") == 2


@pytest.mark.parametrize("name", ["r", "q", "b", "list", "2"])
def test_metadata_free_text_keeps_shortcut_like_values(monkeypatch, name):
    value = terminal.PastedText(name) if name == "r" else name
    feed_keys(monkeypatch, [value, Key.ENTER, Key.DOWN, Key.ENTER, value, Key.ENTER])
    assert settings.choose_title(Path("Book.txt"), "Suggested title") == name
    assert settings.choose_author(Path("Book.txt"), "Suggested author", []) == name


def test_prompt_speech_is_stopped_on_answer_and_can_be_overridden(monkeypatch):
    events = []

    class Speech:
        def __enter__(self):
            return self

        def start(self, text):
            events.append(text)

        def __exit__(self, *_args):
            events.append("stop")

    monkeypatch.setattr(terminal, "Speech", Speech)
    feed_keys(monkeypatch, [Key.ENTER, Key.ENTER])
    saved = notifications.PROMPT_SETTINGS.set(Settings(spoken_prompts=True))
    try:
        assert terminal.read_text("Continue?") == ""
        override = notifications.PROMPT_OVERRIDE.set(False)
        try:
            assert terminal.read_text("Again?") == ""
        finally:
            notifications.PROMPT_OVERRIDE.reset(override)
    finally:
        notifications.PROMPT_SETTINGS.reset(saved)
    assert events == ["Continue?", "stop", "stop"]
