import zipfile

import pytest

from audiobook_maker import web_input
from audiobook_maker.common import ProjectPaths


@pytest.mark.parametrize(
    ("limit", "value"),
    [
        ("MAX_ARCHIVE_ENTRIES", 1),
        ("MAX_ARCHIVE_MEMBER_BYTES", 3),
        ("MAX_ARCHIVE_BYTES", 7),
    ],
)
def test_archive_limits(limit, value, tmp_path, monkeypatch):
    source = tmp_path / "Book.epub"
    with zipfile.ZipFile(source, "w") as archive:
        archive.writestr("chapter1.xhtml", "One.")
        archive.writestr("chapter2.xhtml", "Two.")

    web_input._check_archive(source)
    monkeypatch.setattr(web_input, limit, value)
    with pytest.raises(ValueError, match="too large or complex"):
        web_input._check_archive(source)


def test_reader_process_has_a_deadline(tmp_path, monkeypatch):
    paths = ProjectPaths.from_project_dir(tmp_path)
    source = tmp_path / "Book.txt"
    source.write_text("A short book.", encoding="utf-8")
    monkeypatch.setattr(web_input, "WALL_SECONDS", 0)
    with pytest.raises(ValueError, match="too large or complex"):
        web_input.analyse_source(source, paths)
