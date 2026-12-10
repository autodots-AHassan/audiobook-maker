from pathlib import Path

import pytest

from audiobook_maker import migration


@pytest.fixture
def old_installation(tmp_path, monkeypatch):
    support = tmp_path / "Library/Application Support/Audiobook Maker"
    entry = support / "venv/bin/audiobook"
    entry.parent.mkdir(parents=True)
    entry.write_text("legacy executable")
    (support / "settings.json").write_text('{"voice":"Daniel"}')
    project = tmp_path / "Projects"
    project.mkdir()
    (project / "Book.txt").write_text("a user's book")
    command = tmp_path / ".local/bin/audiobook"
    command.parent.mkdir(parents=True)
    profile = tmp_path / ".zprofile"
    profile.write_text('export PATH="$HOME/.local/bin:$PATH"\n')
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(migration, "APPLICATION_SUPPORT_DIR", support)
    return support, entry, project, command, profile


def test_migration_is_idempotent_and_preserves_preferences_and_user_files(old_installation):
    support, entry, project, command, profile = old_installation
    command.symlink_to(entry)
    migration.migrate_legacy_installation()
    migration.migrate_legacy_installation()
    assert not command.is_symlink()
    assert entry.read_text() == "legacy executable"
    assert (support / "settings.json").read_text() == '{"voice":"Daniel"}'
    assert (project / "Book.txt").read_text() == "a user's book"
    assert profile.read_text() == 'export PATH="$HOME/.local/bin:$PATH"\n'


@pytest.mark.parametrize("symlink", [True, False])
def test_migration_leaves_an_unrelated_command_intact(old_installation, symlink):
    _, _, _, command, _ = old_installation
    unrelated = command.with_name("other-command")
    unrelated.write_text("other executable")
    if symlink:
        command.symlink_to(unrelated)
    else:
        command.write_text("other executable")
    with pytest.raises(RuntimeError):
        migration.migrate_legacy_installation()
    assert command.read_text() == "other executable"
