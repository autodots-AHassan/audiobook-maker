from contextlib import contextmanager

import pytest

from audiobook_maker import settings, terminal
from audiobook_maker.common import Settings
from audiobook_maker.terminal import GoBack, Key, Selection


def feed_keys(monkeypatch, keys):
    iterator = iter(keys)

    @contextmanager
    def keys_from_terminal():
        yield lambda: next(iterator)

    monkeypatch.setattr(terminal, "terminal_keys", keys_from_terminal)


def test_menu_prints_each_selected_item_once(monkeypatch, capsys):
    feed_keys(monkeypatch, [Key.UP, Key.DOWN, Key.DOWN, Key.ENTER])
    assert terminal.choose("Audio format", [("m4b", "M4B"), ("mp3", "MP3")]) == "mp3"
    assert capsys.readouterr().out.splitlines() == ["Audio format", "M4B", "MP3"]


def test_voice_search_keeps_query_position_and_recovers_when_there_are_no_matches(monkeypatch, capsys):
    choices = [("daniel", "Daniel"), ("sam", "Samantha"), ("serena", "Serena")]
    state = Selection("daniel")
    feed_keys(monkeypatch, ["s", Key.DOWN, Key.ESCAPE, Key.ENTER])
    with pytest.raises(GoBack):
        terminal.choose("Voices", choices, state=state, searchable=True)
    assert state.query == "s"
    assert terminal.choose("Voices", choices, state=state, searchable=True) == "serena"
    feed_keys(monkeypatch, ["xyz", Key.ENTER, Key.CLEAR, Key.ENTER])
    assert terminal.choose("Voices", choices, state=state, searchable=True) == "serena"
    assert "No matches" in capsys.readouterr().out


def test_run_original_action_accepts_saved_default(monkeypatch):
    feed_keys(monkeypatch, [Key.ENTER])
    assert settings.choose_run_original_action("archive") == "archive"


def test_book_original_action_can_apply_to_remaining_books(monkeypatch):
    feed_keys(monkeypatch, [Key.DOWN, Key.ENTER, Key.ESCAPE, Key.ENTER, Key.DOWN, Key.ENTER])
    assert settings.choose_book_original_action("Example") == ("archive", True)


def test_settings_returns_to_updated_selection_and_saves_once(monkeypatch, capsys, tmp_path):
    feed_keys(monkeypatch, [Key.DOWN, Key.ENTER, Key.ENTER, Key.DOWN, Key.ENTER,
                           Key.ESCAPE, Key.ESCAPE])
    path = tmp_path / "settings.json"
    settings.change_settings(Settings())
    assert settings.load_settings().verbosity == "detailed"
    output = capsys.readouterr().out
    assert "Amount of progress detail. Detailed" in output
    assert "Feedback and announcements" in output
    assert output.splitlines().count("Settings saved") == 1
    assert path.is_file()


def test_repeat_menu_selection_without_reprinting_menu(monkeypatch, capsys):
    feed_keys(monkeypatch, [Key.DOWN, "r", Key.ENTER])
    assert settings.confirm("Keep this section?") is True
    assert capsys.readouterr().out.splitlines() == ["Keep this section?", "No", "Yes", "Yes"]


def test_repeat_keeps_voice_search_and_allows_r_in_the_query(monkeypatch, capsys):
    voices = [("sam", "Samantha"), ("serena", "Serena"), ("sarah", "Sarah")]
    state = Selection("sam")
    feed_keys(monkeypatch, ["r", "s", "e", "r", Key.UP, "r", Key.ENTER])
    assert terminal.choose("Voice", voices, state=state, searchable=True) == "serena"
    assert state.query == "ser"
    assert capsys.readouterr().out.splitlines() == [
        "Voice", "Type to search.", "Samantha", "Samantha", "Serena", "Serena",
    ]


def test_repeat_text_prompt_preserves_words_containing_r(monkeypatch, capsys):
    feed_keys(monkeypatch, ["r", Key.ENTER, "r", "e", "a", "d", Key.ENTER])
    assert terminal.read_text("Enter a title.") == "read"
    assert capsys.readouterr().out.splitlines() == ["Enter a title.", "r", "Enter a title.", "read"]


def test_reading_speed_retries_with_one_message(monkeypatch, capsys):
    feed_keys(monkeypatch, ["12", Key.ENTER, "no", Key.ENTER, "300", Key.ENTER])
    assert settings._choose_setting("rate", Settings()) == 300
    output = capsys.readouterr().out
    assert output.count("Reading speed in words per minute") == 1
    assert output.count("Enter a whole number from 80 to 500.") == 2


def test_repeat_numeric_prompt_preserves_a_partially_typed_value(monkeypatch, capsys):
    feed_keys(monkeypatch, ["3", "r", "00", Key.ENTER])
    assert settings._choose_setting("rate", Settings()) == 300
    assert capsys.readouterr().out.count("Reading speed in words per minute") == 2


def test_leaving_settings_without_edits_does_not_announce_saved(monkeypatch, capsys, tmp_path):
    feed_keys(monkeypatch, [Key.ENTER, Key.ESCAPE, Key.ESCAPE])
    settings.change_settings(Settings())
    assert "Settings saved" not in capsys.readouterr().out
    assert not (tmp_path / "settings.json").exists()


def test_confirmed_reset_announces_saved_only_for_a_change(monkeypatch, capsys):
    reset_menu = [Key.END, Key.ENTER, Key.ENTER, Key.DOWN, Key.ENTER, Key.ESCAPE, Key.ESCAPE]
    feed_keys(monkeypatch, reset_menu)
    settings.change_settings(Settings(rate=300))
    assert settings.load_settings() == Settings()
    assert capsys.readouterr().out.splitlines().count("Settings saved") == 1

    feed_keys(monkeypatch, reset_menu)
    settings.change_settings(Settings())
    assert "Settings saved" not in capsys.readouterr().out
