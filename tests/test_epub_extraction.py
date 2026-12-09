from pathlib import Path

from audiobook_maker import extractors


def document(item_id: str, name: str, html: str):
    return extractors.EpubDocument(item_id, name, html.encode("utf-8"), False)


def book_with_documents(items, toc, title=None, author=None):
    return extractors.EpubBook(items, toc, title, author, None)


def test_multi_anchor_epub_uses_toc_anchors(monkeypatch):

    html = """

    <html><body>

    <p>Front matter text.</p>

    <h1 id="chapter-1">Chapter I</h1>

    <p>First chapter body.</p>

    <h2 id="chapter-2">Chapter II</h2>

    <p>Second chapter body.</p>

    <h2 id="chapter-3">Chapter III</h2>

    <p>Third chapter body.</p>

    </body></html>

    """

    item = document("book", "book.xhtml", html)

    book = book_with_documents(
        [item],
        [
            ("Chapter I", "book.xhtml#chapter-1"),
            ("Chapter II", "book.xhtml#chapter-2"),
            ("Chapter III", "book.xhtml#chapter-3"),
        ],
    )

    result = extractors._extract_epub_multi_anchor_structure(book)

    assert result is not None

    text, details = result

    assert "<<<AUDIOBOOK_STRUCTURED_CHAPTER_START>>>" in text

    assert text.count("<<<AUDIOBOOK_STRUCTURED_CHAPTER_START>>>") == 3

    assert "Chapter I" in text

    assert "First chapter body." in text

    assert "Chapter II" in text

    assert "Second chapter body." in text

    assert "Chapter III" in text

    assert "Third chapter body." in text

    assert any("chapter links in the EPUB contents list" in detail for detail in details)


def test_extract_epub_text_uses_one_document_per_chapter_structure(monkeypatch, tmp_path):

    items = [
        document("front", "front.xhtml", "<html><body><p>Dedication text.</p></body></html>"),
        document(
            "c1",
            "chapter1.xhtml",
            "<html><body><h1>Chapter One</h1><p>" + "word " * 100 + "</p></body></html>",
        ),
        document(
            "c2",
            "chapter2.xhtml",
            "<html><body><h1>Chapter Two</h1><p>" + "word " * 100 + "</p></body></html>",
        ),
        document(
            "c3",
            "chapter3.xhtml",
            "<html><body><h1>Chapter Three</h1><p>" + "word " * 100 + "</p></body></html>",
        ),
    ]

    book = book_with_documents(
        items,
        [
            ("Chapter One", "chapter1.xhtml"),
            ("Chapter Two", "chapter2.xhtml"),
            ("Chapter Three", "chapter3.xhtml"),
        ],
        "Test Book",
        "Test Author",
    )

    monkeypatch.setattr(extractors, "_read_epub", lambda path: book)

    output = tmp_path / "book.txt"

    result = extractors.extract_epub_text(Path("book.epub"), output)

    assert result.source_type == "EPUB"

    assert result.metadata_title == "Test Book"

    assert result.metadata_author == "Test Author"

    assert result.text.count("<<<AUDIOBOOK_STRUCTURED_CHAPTER_START>>>") == 3

    assert "Dedication text." in result.text

    assert any("Chapters follow the EPUB contents list" in detail for detail in result.details)

    assert output.exists()


def test_extract_epub_text_falls_back_to_heading_mode(monkeypatch, tmp_path):

    html = """

    <html><body>

    <h1>Chapter One</h1>

    <p>First body text.</p>

    <h1>Chapter Two</h1>

    <p>Second body text.</p>

    </body></html>

    """

    item = document("book", "book.xhtml", html)

    book = book_with_documents(
        [item],
        [],
    )

    monkeypatch.setattr(extractors, "_read_epub", lambda path: book)

    output = tmp_path / "book.txt"

    result = extractors.extract_epub_text(Path("book.epub"), output)

    assert "Chapter One" in result.text

    assert "First body text." in result.text

    assert "Chapter Two" in result.text

    assert "Second body text." in result.text

    assert any("Chapters follow headings in the text" in detail for detail in result.details)

    assert output.exists()
