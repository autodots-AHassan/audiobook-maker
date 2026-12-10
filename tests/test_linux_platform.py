"""Linux behaviour of the platform layer: eSpeak NG voices, XDG folders, Trash and feedback."""

import argparse
from types import SimpleNamespace

import pytest

from audiobook_maker import audio, cli, files, notifications, settings, system
from audiobook_maker.common import Settings


@pytest.fixture(autouse=True)
def linux_platform(monkeypatch):
    """These tests exercise the Linux branch, whatever platform runs them."""
    monkeypatch.setattr(system, "IS_MACOS", False)
    monkeypatch.setenv("AUDIOBOOK_MAKER_SPEECH_ENGINE", "espeak")


ESPEAK_VOICES = """Pty Language       Age/Gender VoiceName          File                 Other Languages
 5  af              --/M      Afrikaans          gmw/af
 2  en-gb           --/M      English_(Great_Britain) gmw/en               (en 2)
 3  en-uk           --/M      english-mb-en1     mb/mb-en1            (en-gb 3)(en 2)
 2  en-us           --/M      English_(America)  gmw/en-US            (en 3)
 5  fr-fr           --/M      French_(France)    roa/fr               (fr 5)
"""


def fake_which(*available):
    return lambda name: f"/usr/bin/{name}" if name in available else None


def test_settings_live_in_xdg_config(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    assert system.application_data_dir() == tmp_path / "config" / "audiobook-maker"
    monkeypatch.delenv("XDG_CONFIG_HOME")
    assert system.application_data_dir().parts[-2:] == (".config", "audiobook-maker")


def test_espeak_defaults_and_labels():
    assert system.speech_engine() == "espeak"
    assert system.default_voice() == "en-us"
    assert system.default_rate() == 200
    assert system.narrator_label("en-gb") == "eSpeak NG en-gb"
    assert system.notifications_label() == "Desktop notifications"


def test_espeak_voices_skip_mbrola_and_put_default_first(monkeypatch):
    monkeypatch.setattr(
        system.subprocess,
        "run",
        lambda *_a, **_k: SimpleNamespace(returncode=0, stdout=ESPEAK_VOICES),
    )
    assert system.list_voices() == [
        ("en-us", "English (America) (en-us)"),
        ("en-gb", "English (Great Britain) (en-gb)"),
        ("af", "Afrikaans (af)"),
        ("fr-fr", "French (France) (fr-fr)"),
    ]
    assert settings.get_installed_voices()[0] == "en-us"


def test_speech_audio_uses_espeak(tmp_path, monkeypatch):
    text_file = tmp_path / "chapter.txt"
    text_file.write_text("Example chapter.", encoding="utf-8")
    wav_file = tmp_path / "chapter.wav"
    commands = []

    def fake_run(command, description):
        commands.append(command)
        wav_file.write_bytes(b"RIFF")

    monkeypatch.setattr(audio, "run_command", fake_run)
    audio._create_speech_audio(text_file, wav_file, Settings(voice="en-gb", rate=180))

    assert commands == [
        ["espeak-ng", "-v", "en-gb", "-s", "180", "-f", str(text_file), "-w", str(wav_file)]
    ]


def test_missing_tools_explain_the_distribution_package(monkeypatch):
    monkeypatch.setattr(system.shutil, "which", fake_which("apt-get"))
    assert system.install_hint("pdftotext") == "Install it with: sudo apt install poppler-utils"
    with pytest.raises(RuntimeError, match="sudo apt install ffmpeg"):
        cli.check_tool("ffmpeg")
    with pytest.raises(RuntimeError, match="sudo apt install espeak-ng"):
        cli.check_tool("say")

    monkeypatch.setattr(system.shutil, "which", fake_which("dnf"))
    assert system.install_hint("ffmpeg") == "Install it with: sudo dnf install ffmpeg-free"


@pytest.mark.parametrize("feature", ["notifications", "completion_sound", "spoken_completion"])
def test_completion_feedback_uses_linux_tools(monkeypatch, feature):
    commands = []
    monkeypatch.setattr(notifications, "_play", commands.append)
    monkeypatch.setattr(system.shutil, "which", fake_which("notify-send", "canberra-gtk-play"))
    choices = dict.fromkeys(("notifications", "completion_sound", "spoken_completion"), False)
    choices[feature] = True

    notifications.notify_run_complete(2, 1, Settings(**choices))

    expected = {
        "notifications": "/usr/bin/notify-send",
        "completion_sound": "/usr/bin/canberra-gtk-play",
        "spoken_completion": "espeak-ng",
    }
    assert [command[0] for command in commands] == [expected[feature]]
    if feature == "notifications":
        assert commands[0][-1] == "2 books are ready. Could not convert 1 book."
        assert "critical" in commands[0]
    if feature == "completion_sound":
        assert commands[0][-1] == "dialog-error"


def test_feedback_is_skipped_when_tools_are_missing(monkeypatch):
    commands = []
    monkeypatch.setattr(notifications, "_play", commands.append)
    monkeypatch.setattr(system.shutil, "which", fake_which())
    monkeypatch.setattr(system, "FREEDESKTOP_SOUNDS", system.Path("/nonexistent"))
    notifications.notify_run_complete(1, 0, Settings(notifications=True, completion_sound=True))
    assert commands == []


def test_trash_follows_freedesktop_spec(tmp_path, monkeypatch):
    source = tmp_path / "Book (draft).txt"
    data_home = tmp_path / "data"
    monkeypatch.setattr(system.shutil, "which", fake_which())
    monkeypatch.setenv("XDG_DATA_HOME", str(data_home))

    for _ in range(2):
        source.write_text("test", encoding="utf-8")
        assert (
            files.handle_successful_original(source, "trash", tmp_path)
            == "Original moved to the Bin."
        )

    trash = data_home / "Trash"
    assert sorted(p.name for p in (trash / "files").iterdir()) == [
        "Book (draft) (2).txt",
        "Book (draft).txt",
    ]
    info = (trash / "info" / "Book (draft).txt.trashinfo").read_text(encoding="utf-8")
    assert info.startswith("[Trash Info]\nPath=/")
    assert "Book%20%28draft%29.txt" in info and "DeletionDate=" in info


def test_trash_prefers_gio(tmp_path, monkeypatch):
    source = tmp_path / "Book.txt"
    source.write_text("test", encoding="utf-8")
    calls = []

    def fake_run(command, **_kwargs):
        calls.append(command)
        source.unlink()
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(system.shutil, "which", fake_which("gio"))
    monkeypatch.setattr(system.subprocess, "run", fake_run)
    assert (
        files.handle_successful_original(source, "trash", tmp_path) == "Original moved to the Bin."
    )
    assert calls == [["gio", "trash", str(source)]]


def test_forget_settings_removes_only_settings(tmp_path, monkeypatch, capsys):
    settings_path = tmp_path / "config" / "settings.json"
    settings_path.parent.mkdir()
    settings_path.write_text("{}", encoding="utf-8")
    (settings_path.parent / "settings.json.corrupt-20260101-000000").write_text(
        "x", encoding="utf-8"
    )
    book = tmp_path / "Book.txt"
    book.write_text("keep me", encoding="utf-8")
    monkeypatch.setattr(settings, "SETTINGS_PATH", settings_path)
    monkeypatch.setattr(cli, "SETTINGS_PATH", settings_path)

    monkeypatch.setattr("builtins.input", lambda _prompt: "")
    assert cli._forget_settings(argparse.Namespace(non_interactive=False)) == 0
    assert settings_path.exists() and "Settings kept." in capsys.readouterr().out

    monkeypatch.setattr("builtins.input", lambda _prompt: "delete")
    assert cli._forget_settings(argparse.Namespace(non_interactive=False)) == 0
    assert not settings_path.parent.exists()
    assert book.read_text(encoding="utf-8") == "keep me"
    assert "Deleted 2 settings files." in capsys.readouterr().out

    assert cli._forget_settings(argparse.Namespace(non_interactive=True)) == 0
    assert "no saved settings" in capsys.readouterr().out
