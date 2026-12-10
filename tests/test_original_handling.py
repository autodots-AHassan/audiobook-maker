from types import SimpleNamespace

import audiobook_maker.files as files
import audiobook_maker.system as system


def test_keep_leaves_original_in_place(tmp_path):

    source = tmp_path / "Book.txt"

    source.write_text("test", encoding="utf-8")

    result = files.handle_successful_original(
        source,
        "keep",
        tmp_path / "Converted Originals",
    )

    assert source.exists()

    assert result == "Original kept in Books to Convert."


def test_archive_moves_original(tmp_path, monkeypatch):

    source = tmp_path / "Book.txt"

    source.write_text("test", encoding="utf-8")

    archive = tmp_path / "Converted Originals"

    result = files.handle_successful_original(
        source,
        "archive",
        archive,
    )

    assert not source.exists()

    assert (archive / "Book.txt").exists()

    assert result == "Original moved to Converted Originals as: Book.txt"


def test_archive_uses_unique_name(tmp_path, monkeypatch):

    source = tmp_path / "Book.txt"

    source.write_text("new", encoding="utf-8")

    archive = tmp_path / "Converted Originals"

    archive.mkdir()

    (archive / "Book.txt").write_text("existing", encoding="utf-8")

    result = files.handle_successful_original(
        source,
        "archive",
        archive,
    )

    assert not source.exists()

    assert (archive / "Book.txt").read_text(encoding="utf-8") == "existing"

    assert (archive / "Book (2).txt").read_text(encoding="utf-8") == "new"

    assert result == "Original moved to Converted Originals as: Book (2).txt"


def test_trash_reports_success_when_original_disappears(tmp_path, monkeypatch):

    source = tmp_path / "Book.txt"

    source.write_text("test", encoding="utf-8")

    def fake_run(*args, **kwargs):

        source.unlink()

        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(system, "IS_MACOS", True)
    monkeypatch.setattr(system.subprocess, "run", fake_run)

    result = files.handle_successful_original(
        source,
        "trash",
        tmp_path / "Converted Originals",
    )

    assert not source.exists()

    assert result == "Original moved to the Bin."


def test_linux_trash_follows_freedesktop_spec(tmp_path, monkeypatch):
    source = tmp_path / "Book (draft).txt"
    source.write_text("test", encoding="utf-8")
    data_home = tmp_path / "data"

    monkeypatch.setattr(system, "IS_MACOS", False)
    monkeypatch.setattr(system.shutil, "which", lambda _name: None)
    monkeypatch.setenv("XDG_DATA_HOME", str(data_home))

    for _ in range(2):
        source.write_text("test", encoding="utf-8")
        result = files.handle_successful_original(source, "trash", tmp_path / "Converted")
        assert result == "Original moved to the Bin."

    trash = data_home / "Trash"
    assert sorted(p.name for p in (trash / "files").iterdir()) == [
        "Book (draft) (2).txt",
        "Book (draft).txt",
    ]
    info = (trash / "info" / "Book (draft).txt.trashinfo").read_text(encoding="utf-8")
    assert info.startswith("[Trash Info]\nPath=/")
    assert "Book%20%28draft%29.txt" in info
    assert "DeletionDate=" in info


def test_linux_trash_prefers_gio(tmp_path, monkeypatch):
    source = tmp_path / "Book.txt"
    source.write_text("test", encoding="utf-8")
    calls = []

    def fake_run(command, **_kwargs):
        calls.append(command)
        source.unlink()
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(system, "IS_MACOS", False)
    monkeypatch.setattr(
        system.shutil, "which", lambda name: "/usr/bin/gio" if name == "gio" else None
    )
    monkeypatch.setattr(system.subprocess, "run", fake_run)

    assert (
        files.handle_successful_original(source, "trash", tmp_path) == "Original moved to the Bin."
    )
    assert calls == [["gio", "trash", str(source)]]
