"""Piper neural voices: detection, voice files, speed and the download command."""

import json
import sys

import pytest

from audiobook_maker import audio, cli, notifications, system
from audiobook_maker.common import Settings


def write_voice(folder, name, dataset, country, quality="medium"):
    (folder / f"{name}.onnx").write_bytes(b"onnx")
    (folder / f"{name}.onnx.json").write_text(
        json.dumps(
            {
                "dataset": dataset,
                "audio": {"quality": quality},
                "language": {"name_english": "English", "country_english": country},
            }
        ),
        encoding="utf-8",
    )


@pytest.fixture
def voices_dir(tmp_path, monkeypatch):
    folder = tmp_path / "voices"
    folder.mkdir()
    monkeypatch.setattr(system, "IS_MACOS", False)
    monkeypatch.delenv("AUDIOBOOK_MAKER_SPEECH_ENGINE", raising=False)
    monkeypatch.setenv("AUDIOBOOK_MAKER_PIPER_VOICES", str(folder))
    monkeypatch.setattr(system, "piper_installed", lambda: True)
    monkeypatch.setattr(
        system.shutil, "which", lambda name: f"/usr/bin/{name}" if name == "espeak-ng" else None
    )
    return folder


def test_piper_is_chosen_only_with_a_voice(voices_dir, monkeypatch):
    assert system.speech_engine() == "espeak"
    write_voice(voices_dir, "en_GB-alan-medium", "alan", "Great Britain")
    assert system.speech_engine() == "piper"
    assert system.speech_engine_name() == "Piper"
    monkeypatch.setattr(system, "piper_installed", lambda: False)
    assert system.speech_engine() == "espeak"
    monkeypatch.setattr(system, "piper_installed", lambda: True)
    monkeypatch.setattr(system.shutil, "which", lambda name: "/usr/bin/say")
    assert system.speech_engine() == "macos"


def test_piper_voices_defaults_and_labels(voices_dir):
    write_voice(voices_dir, "de_DE-thorsten-high", "thorsten", "Germany", "high")
    write_voice(voices_dir, "en_US-lessac-medium", "lessac", "United States")
    (voices_dir / "broken.onnx").write_bytes(b"no config beside it")
    assert system.list_voices() == [
        ("en_US-lessac-medium", "Lessac (English, United States), medium quality (en_US-lessac-medium)"),
        ("de_DE-thorsten-high", "Thorsten (English, Germany), high quality (de_DE-thorsten-high)"),
    ]
    assert system.default_voice() == "en_US-lessac-medium"
    assert system.default_rate() == system.PIPER_NATURAL_RATE
    assert system.narrator_label("en_US-lessac-medium") == "Piper en_US-lessac-medium"


def test_piper_voices_folder_follows_xdg(monkeypatch, tmp_path):
    monkeypatch.setattr(system, "IS_MACOS", False)
    monkeypatch.delenv("AUDIOBOOK_MAKER_PIPER_VOICES", raising=False)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    assert system.piper_voices_dir() == tmp_path / "audiobook-maker" / "piper-voices"


def test_speech_audio_uses_piper_with_length_scale(voices_dir, tmp_path, monkeypatch):
    write_voice(voices_dir, "en_GB-alan-medium", "alan", "Great Britain")
    text_file = tmp_path / "chapter.txt"
    text_file.write_text("Example chapter.", encoding="utf-8")
    wav_file = tmp_path / "chapter.wav"
    commands = []

    def fake_run(command, description):
        commands.append(command)
        wav_file.write_bytes(b"RIFF")

    monkeypatch.setattr(audio, "run_command", fake_run)
    rate = system.PIPER_NATURAL_RATE * 2
    audio._create_speech_audio(text_file, wav_file, Settings(voice="en_GB-alan-medium", rate=rate))
    assert commands == [
        [
            *system.piper_command(),
            "-m",
            str(voices_dir / "en_GB-alan-medium.onnx"),
            "-i",
            str(text_file),
            "-f",
            str(wav_file),
            "--length-scale",
            "0.500",
        ]
    ]

    with pytest.raises(RuntimeError, match="not installed"):
        audio._create_speech_audio(text_file, wav_file, Settings(voice="en_US-missing-low"))
    with pytest.raises(RuntimeError, match="not a Piper voice"):
        audio._create_speech_audio(text_file, wav_file, Settings(voice="../../etc/passwd"))


def test_missing_piper_or_voices_explain_the_fix(voices_dir, monkeypatch):
    monkeypatch.setenv("AUDIOBOOK_MAKER_SPEECH_ENGINE", "piper")
    with pytest.raises(RuntimeError, match="--download-voice en_US-lessac-medium"):
        system.check_speech_engine()
    monkeypatch.setattr(system, "piper_installed", lambda: False)
    with pytest.raises(RuntimeError, match="pipx inject audiobook-maker piper-tts"):
        system.check_speech_engine()


def test_spoken_prompts_with_piper_use_a_fast_engine(voices_dir, monkeypatch):
    write_voice(voices_dir, "en_GB-alan-medium", "alan", "Great Britain")
    assert system.speak_command("Hello") == ["espeak-ng", "--", "Hello"]
    monkeypatch.setattr(system.shutil, "which", lambda name: None)
    monkeypatch.setenv("AUDIOBOOK_MAKER_SPEECH_ENGINE", "piper")
    assert system.speak_command("Hello") is None
    started = []
    monkeypatch.setattr(notifications.subprocess, "Popen", lambda *a, **k: started.append(a))
    notifications.Speech().start("Hello")
    assert started == []


def test_download_voice_runs_the_piper_downloader(voices_dir, monkeypatch, capsys):
    ran = []

    def fake_run(command):
        ran.append(command)
        return type("Result", (), {"returncode": 0})()

    monkeypatch.setattr(cli, "piper_installed", lambda: True)
    monkeypatch.setattr(cli.subprocess, "run", fake_run)

    def run_cli(*args):
        monkeypatch.setattr(sys, "argv", ["audiobook", *args])
        return cli.main()

    assert run_cli("--download-voice", "en_GB-alan-medium") == 0
    assert ran[-1][-4:] == ["piper.download_voices", "--data-dir", str(voices_dir), "en_GB-alan-medium"]
    assert run_cli("--download-voice") == 0
    assert ran[-1][-1] == str(voices_dir)
    assert "piper-samples" in capsys.readouterr().out

    monkeypatch.setattr(cli, "piper_installed", lambda: False)
    assert run_cli("--download-voice", "en_GB-alan-medium") == 1
    assert "pipx inject" in capsys.readouterr().out
