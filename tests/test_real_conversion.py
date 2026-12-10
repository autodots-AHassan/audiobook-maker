"""Exercise the detected speech engine and inspect the actual audio with ffprobe."""

import json
import os
import shutil
import subprocess
import sys
import zipfile

import pytest

from audiobook_maker.common import docx
from audiobook_maker.settings import get_installed_voices
from audiobook_maker.system import default_voice, narrator_label, speech_engine


def make_epub(path, cover, *, epub3):
    chapter = """<html xmlns="http://www.w3.org/1999/xhtml"><body>
      <h1 id="one">Chapter One</h1><p>We set out across the harbour.</p>
      <h1 id="two">Chapter Two</h1><p>We saw birds above the cliffs.</p>
      <h1 id="three">Chapter Three</h1><p>We returned home after dark.</p>
      </body></html>"""
    container = """<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container" version="1.0">
      <rootfiles><rootfile full-path="Book/package.opf"
      media-type="application/oebps-package+xml"/></rootfiles></container>"""
    navigation_item = (
        '<item id="toc" href="Navigation/nav.xhtml" properties="nav" media-type="application/xhtml+xml"/>'
        if epub3 else '<item id="toc" href="Navigation/toc.ncx" media-type="application/x-dtbncx+xml"/>'
    )
    version = "3.0" if epub3 else "2.0"
    cover_property = 'properties="cover-image"' if epub3 else ""
    cover_metadata = "" if epub3 else '<meta name="cover" content="cover"/>'
    toc_attribute = "" if epub3 else 'toc="toc"'
    package = f"""<package xmlns="http://www.idpf.org/2007/opf" version="{version}" unique-identifier="book-id">
      <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
      <dc:identifier id="book-id">urn:abm:test</dc:identifier><dc:title>Ocean Test</dc:title>
      <dc:creator>Jane Example</dc:creator><dc:language>en</dc:language>{cover_metadata}
      </metadata><manifest>
      <item id="chapter" href="Text/Book%20Section.xhtml" media-type="application/xhtml+xml"/>
      <item id="cover" href="Images/Blue%20Cover.png" media-type="image/png" {cover_property}/>
      {navigation_item}</manifest><spine {toc_attribute}><itemref idref="chapter"/></spine></package>"""
    anchors = [("one", "One"), ("two", "Two"), ("three", "Three")]
    links = "".join(
        f'<li><a href="../Text/Book%20Section.xhtml#{anchor}">Chapter {label}</a></li>'
        for anchor, label in anchors
    )
    nav = (f'<html xmlns:epub="http://www.idpf.org/2007/ops"><body>'
           f'<nav epub:type="toc"><ol>{links}</ol></nav></body></html>')
    points = "".join(
        f'<navPoint id="{anchor}"><navLabel><text>Chapter {label}</text></navLabel>'
        f'<content src="../Text/Book%20Section.xhtml#{anchor}"/></navPoint>'
        for anchor, label in anchors
    )
    ncx = f'<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/"><navMap>{points}</navMap></ncx>'
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("mimetype", "application/epub+zip")
        archive.writestr("META-INF/container.xml", container)
        archive.writestr("Book/package.opf", package)
        archive.writestr("Book/Text/Book Section.xhtml", chapter)
        archive.writestr("Book/Images/Blue Cover.png", cover.read_bytes())
        archive.writestr("Book/Navigation/nav.xhtml" if epub3 else "Book/Navigation/toc.ncx",
                         nav if epub3 else ncx)



@pytest.fixture(scope="module")
def native_voice():
    if not all(shutil.which(tool) for tool in ("ffmpeg", "ffprobe")):
        pytest.skip("Real conversion requires FFmpeg and FFprobe.")
    engine = speech_engine()
    if engine == "macos" and sys.platform == "darwin" and shutil.which("say"):
        return next(voice for voice in get_installed_voices() if voice.startswith("Samantha"))
    if engine == "piper":
        return default_voice()  # Linux with Piper and at least one voice
    if engine == "espeak" and shutil.which("espeak-ng"):
        return "en-us"  # Linux: eSpeak NG
    pytest.skip("Real conversion requires macOS speech, Piper or eSpeak NG.")


def probe(path):
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-show_chapters", "-show_format", "-show_streams",
         "-of", "json", str(path)],
        check=True, capture_output=True, text=True, timeout=20,
    )
    return json.loads(result.stdout)


@pytest.mark.parametrize("kind", ["txt", "pdf", "docx", "epub2", "epub3"])
def test_real_conversion_with_chapters_and_cover(tmp_path, native_voice, kind):
    cover = tmp_path / "cover.png"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=blue:s=128x128",
         "-frames:v", "1", "-threads", "1", str(cover)], check=True, timeout=30,
    )
    text = "Chapter One\n\nThe first chapter.\n\nChapter Two\n\nThe second chapter."
    title, author = "Sample Book", "Tést Author"
    source = tmp_path / f"source.{kind if not kind.startswith('epub') else 'epub'}"
    args = ["--title", title, "--author", author]
    if kind == "txt":
        source.write_text(text, encoding="utf-8")
        shutil.copyfile(cover, source.with_suffix(".png"))
    elif kind == "docx":
        document = docx.Document()
        document.add_picture(str(cover))
        for paragraph in text.split("\n\n"):
            document.add_paragraph(paragraph)
        document.save(str(source))
    elif kind == "pdf":
        if not shutil.which("pdftotext") or not shutil.which("pdftoppm") or not shutil.which("cupsfilter"):
            pytest.skip("Poppler and macOS cupsfilter are required for the PDF test.")
        plain = source.with_suffix(".txt")
        plain.write_text(text, encoding="utf-8")
        with source.open("wb") as output:
            subprocess.run(["cupsfilter", "-m", "application/pdf", str(plain)],
                           stdout=output, stderr=subprocess.PIPE, timeout=30, check=True)
    else:
        make_epub(source, cover, epub3=kind == "epub3")
        title, author = "Ocean Test", "Jane Example"
        args = []

    project = tmp_path / "project"
    home = tmp_path / "home"
    home.mkdir()
    command = [
        sys.executable, "-m", "audiobook_maker", "--source", str(source),
        "--project-dir", str(project), "--output", "both", "--original", "keep",
        "--voice", native_voice, "--jobs", "2", "--notifications", "off", "--verbosity",
        "quiet", "--debug", *args,
    ]
    run = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                         env={**os.environ, "HOME": str(home), "AUDIOBOOK_MAKER_SETTINGS_FILE": str(home / "settings.json")}, timeout=120)
    assert run.returncode == 0, run.stdout + run.stderr
    assert f"{title} is ready." in run.stdout and "Recording the chapters" not in run.stdout
    assert source.exists()
    assert not list(home.rglob("settings.json"))

    outputs = project / "Finished MP3 Audiobooks"
    mp3, *_ = sorted(outputs.rglob("*.mp3"))
    m4b, = outputs.rglob("*.m4b")
    mp3_info = probe(mp3)
    m4b_info = probe(m4b)
    assert mp3_info["format"]["tags"]["album"] == title
    assert mp3_info["format"]["tags"]["artist"] == author
    assert mp3_info["format"]["tags"]["genre"] == "Audiobook"
    tags = mp3_info["format"]["tags"]
    assert (tags.get("comment-Narrator-eng") or tags.get("Narrator")) == narrator_label(native_voice)
    encoding = tags.get("comment-Audio Encoding-eng") or tags.get("Audio Encoding")
    assert encoding == "MP3, 44.1 kHz, 192 kbps"
    assert m4b_info["format"]["tags"]["title"] == title
    assert m4b_info["format"]["tags"]["artist"] == author
    for data in (mp3_info, m4b_info):
        assert float(data["format"]["duration"]) > 0
        assert any(stream["disposition"]["attached_pic"] for stream in data["streams"])
    if kind.startswith("epub"):
        titles = [chapter["tags"]["title"] for chapter in m4b_info["chapters"]]
        assert titles == [title, "Chapter One", "Chapter Two", "Chapter Three"]
    else:
        assert len(m4b_info["chapters"]) >= 2
    report, = (project / "Reports").glob("*.txt")
    assert "The M4B includes a cover image." in report.read_text(encoding="utf-8")
    assert "Chapters processed at once: 2" in report.read_text(encoding="utf-8")


def test_control_c_during_speech_start_preserves_original(tmp_path, native_voice):
    import select
    import signal
    import time

    source = tmp_path / "Long book.txt"
    paragraph = "The boats crossed the harbour at sunrise. " * 1600
    source.write_text(f"Chapter One\n\n{paragraph}\n\nChapter Two\n\n{paragraph}")
    project = tmp_path / "project"
    command = [
        sys.executable, "-m", "audiobook_maker", "--source", str(source),
        "--project-dir", str(project), "--output", "both", "--original", "archive",
        "--voice", native_voice, "--jobs", "2", "--notifications", "off",
    ]
    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as process:
        try:
            message = b""
            deadline = time.monotonic() + 20
            while b"Recording the chapters." not in message and time.monotonic() < deadline:
                if select.select([process.stdout], [], [], 0.1)[0]:
                    new = os.read(process.stdout.fileno(), 4096)
                    if not new:
                        break
                    message += new
            assert b"Recording the chapters." in message, message.decode()
            process.send_signal(signal.SIGINT)
            output, _ = process.communicate(timeout=20)
            assert process.returncode == 130 and b"Cancelled." in output, output.decode()
        finally:
            if process.poll() is None:
                process.kill()
    assert source.exists()
    assert not list(project.rglob("*.mp3"))
    assert not list(project.rglob("*.m4b"))
