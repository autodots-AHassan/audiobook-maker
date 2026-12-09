import posixpath
import re
import subprocess
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional
from urllib.parse import unquote, urlsplit
from xml.etree import ElementTree as ET

from .common import (
    MAIN_HEADING_PATTERN,
    BeautifulSoup,
    ExtractedSource,
    docx,
    run_command,
)
from .text_utils import clean_text, safe_filename

try:
    from bs4 import UnicodeDammit
except ImportError:
    UnicodeDammit = None


def extract_pdf_text(source_path: Path, output_text_path: Path) -> str:
    run_command(
        ["pdftotext", "-layout", str(source_path), str(output_text_path)],
        f"Extracting text from {source_path.name}",
    )
    return output_text_path.read_text(encoding="utf-8", errors="ignore")


def extract_txt_text(source_path: Path, output_text_path: Path) -> str:
    data = source_path.read_text(encoding="utf-8", errors="ignore")
    output_text_path.write_text(data, encoding="utf-8")
    return data


def extract_docx_text(source_path: Path, output_text_path: Path) -> str:
    if docx is None:
        raise RuntimeError(
            "DOCX support is missing. Reinstall Audiobook Maker with Homebrew."
        )
    document = docx.Document(str(source_path))
    paragraphs = [p.text for p in document.paragraphs if p.text and p.text.strip()]
    text = "\n\n".join(paragraphs)
    output_text_path.write_text(text, encoding="utf-8")
    return text


def epub_heading_is_weak(candidate: str) -> bool:
    candidate = re.sub(r"\s+", " ", candidate).strip()
    if not candidate:
        return True
    if re.fullmatch(r"\d+", candidate):
        return True
    if re.fullmatch(r"[IVXLCDM]+", candidate, re.I):
        return True
    if re.fullmatch(
        r"(one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)", candidate, re.I
    ):
        return True
    return False


def choose_best_epub_heading(candidates: list[str]) -> Optional[str]:
    cleaned: list[str] = []
    seen: set[str] = set()

    for candidate in candidates:
        candidate = re.sub(r"\s+", " ", candidate).strip()
        if not candidate:
            continue
        key = candidate.lower()
        if key in seen:
            continue
        seen.add(key)
        cleaned.append(candidate)

    if not cleaned:
        return None

    for candidate in cleaned:
        if MAIN_HEADING_PATTERN.match(candidate):
            return candidate

    if (
        len(cleaned) >= 2
        and epub_heading_is_weak(cleaned[0])
        and not epub_heading_is_weak(cleaned[1])
    ):
        return f"Chapter {cleaned[0]}: {cleaned[1]}"

    for candidate in cleaned:
        if not epub_heading_is_weak(candidate):
            return candidate

    return cleaned[0]


def epub_is_nav_or_toc(item: Any, text: str) -> bool:

    combined_name = f"{item.name} {item.id}".lower()

    word_total = len(text.split())

    sample = text[:1500].lower()

    obvious_toc_name = any(
        token in combined_name
        for token in [
            "nav",
            "toc",
            "contents",
            "table_of_contents",
        ]
    )

    # Only throw away the whole EPUB document when it is clearly a small,

    # navigation-only document.

    if obvious_toc_name and word_total < 500:
        return True

    if "table of contents" in sample and word_total < 500:
        return True

    return False


def _companion_cover_art(source_path: Path) -> Optional[tuple[str, bytes]]:

    mime_types = {
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".png": "image/png",
    }

    for suffix, mime in mime_types.items():
        candidate = source_path.with_suffix(suffix)

        if not candidate.is_file():
            continue

        try:
            data = candidate.read_bytes()

        except Exception:
            continue

        if data:
            return mime, data

    return None


def _epub_xml_local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower()


def _normalise_epub_image_mime(
    mime: Optional[str],
    path: str,
) -> Optional[str]:
    value = (mime or "").lower().strip()

    if value in {"image/jpeg", "image/jpg"}:
        return "image/jpeg"

    if value == "image/png":
        return "image/png"

    suffix = Path(path).suffix.lower()

    if suffix in {".jpg", ".jpeg"}:
        return "image/jpeg"

    if suffix == ".png":
        return "image/png"

    return None


def _valid_epub_image(
    mime: Optional[str],
    data: bytes,
) -> bool:
    if not data:
        return False

    if mime == "image/jpeg":
        return data.startswith(b"\xff\xd8\xff")

    if mime == "image/png":
        return data.startswith(b"\x89PNG\r\n\x1a\n")

    return False


def _read_epub_manifest_image(
    archive: Any,
    opf_directory: str,
    item: dict[str, str],
) -> Optional[tuple[str, bytes]]:
    href = item.get("href", "").strip()

    if not href:
        return None

    try:
        archive_path = _epub_member(opf_directory, href)
    except ValueError:
        return None
    mime = _normalise_epub_image_mime(
        item.get("media-type"),
        archive_path,
    )

    if not mime:
        return None

    try:
        data = archive.read(archive_path)
    except Exception:
        return None

    if not _valid_epub_image(mime, data):
        return None

    return mime, data


def _read_epub_package(
    archive: Any,
) -> tuple[Any, str, dict[str, dict[str, str]], list[dict[str, str]]]:
    container_root = ET.fromstring(archive.read("META-INF/container.xml"))
    opf_path = None

    for element in container_root.iter():
        if _epub_xml_local_name(element.tag) != "rootfile":
            continue

        candidate = element.attrib.get("full-path")

        if candidate:
            opf_path = candidate
            break

    if not opf_path:
        raise ValueError("EPUB package document was not found.")

    opf_root = ET.fromstring(archive.read(opf_path))
    opf_directory = posixpath.dirname(opf_path)
    manifest: dict[str, dict[str, str]] = {}
    manifest_items: list[dict[str, str]] = []

    for element in opf_root.iter():
        if _epub_xml_local_name(element.tag) != "item":
            continue

        item = dict(element.attrib)
        item_id = item.get("id")
        manifest_items.append(item)

        if item_id:
            manifest[item_id] = item

    return opf_root, opf_directory, manifest, manifest_items


def _find_epub3_cover_image(
    archive: Any,
    opf_directory: str,
    manifest_items: list[dict[str, str]],
) -> Optional[tuple[str, bytes]]:
    for item in manifest_items:
        properties = set(item.get("properties", "").split())

        if "cover-image" not in properties:
            continue

        result = _read_epub_manifest_image(
            archive,
            opf_directory,
            item,
        )

        if result:
            return result

    return None


def _find_epub2_cover_image(
    archive: Any,
    opf_root: Any,
    opf_directory: str,
    manifest: dict[str, dict[str, str]],
) -> Optional[tuple[str, bytes]]:
    for element in opf_root.iter():
        if _epub_xml_local_name(element.tag) != "meta":
            continue

        if element.attrib.get("name", "").lower() != "cover":
            continue

        cover_id = element.attrib.get("content")

        if not cover_id:
            continue

        item = manifest.get(cover_id)

        if not item:
            continue

        result = _read_epub_manifest_image(
            archive,
            opf_directory,
            item,
        )

        if result:
            return result

    return None


def _find_epub_guide_cover_image(
    archive: Any,
    opf_root: Any,
    opf_directory: str,
    manifest_items: list[dict[str, str]],
) -> Optional[tuple[str, bytes]]:
    for element in opf_root.iter():
        if _epub_xml_local_name(element.tag) != "reference":
            continue

        if "cover" not in element.attrib.get("type", "").lower():
            continue

        href_base = element.attrib.get("href", "").split("#", 1)[0]

        for item in manifest_items:
            if item.get("href", "").split("#", 1)[0] != href_base:
                continue

            result = _read_epub_manifest_image(
                archive,
                opf_directory,
                item,
            )

            if result:
                return result

    return None


def _likely_epub_cover_wrappers(
    manifest_items: list[dict[str, str]],
) -> list[dict[str, str]]:
    wrappers = []

    for item in manifest_items:
        identity = f"{item.get('id', '')} {item.get('href', '')}".lower()
        media_type = item.get("media-type", "").lower()

        if "cover" in identity and any(token in media_type for token in ["xhtml", "html", "svg"]):
            wrappers.append(item)

    return wrappers


def _find_epub_wrapper_cover_image(
    archive: Any,
    opf_directory: str,
    manifest_items: list[dict[str, str]],
) -> Optional[tuple[str, bytes]]:
    for wrapper in _likely_epub_cover_wrappers(manifest_items):
        try:
            wrapper_path = _epub_member(opf_directory, wrapper["href"])
            wrapper_root = ET.fromstring(archive.read(wrapper_path))
        except Exception:
            continue

        wrapper_directory = posixpath.dirname(wrapper_path)

        for element in wrapper_root.iter():
            reference = (
                element.attrib.get("src")
                or element.attrib.get("href")
                or element.attrib.get("{http://www.w3.org/1999/xlink}href")
            )

            if not reference:
                continue

            try:
                image_path = _epub_member(wrapper_directory, reference)
            except ValueError:
                continue
            mime = _normalise_epub_image_mime(None, image_path)

            if not mime:
                continue

            try:
                data = archive.read(image_path)
            except Exception:
                continue

            if _valid_epub_image(mime, data):
                return mime, data

    return None


def _find_named_epub_manifest_cover(
    archive: Any,
    opf_directory: str,
    manifest_items: list[dict[str, str]],
) -> Optional[tuple[str, bytes]]:
    for item in manifest_items:
        identity = f"{item.get('id', '')} {item.get('href', '')}".lower()

        if "cover" not in identity:
            continue

        result = _read_epub_manifest_image(
            archive,
            opf_directory,
            item,
        )

        if result:
            return result

    return None


def _find_epub_archive_cover(
    archive: zipfile.ZipFile,
    opf_root: ET.Element,
    directory: str,
    manifest: dict[str, dict[str, str]],
    items: list[dict[str, str]],
) -> Optional[tuple[str, bytes]]:
    strategies = [
        lambda: _find_epub3_cover_image(archive, directory, items),
        lambda: _find_epub2_cover_image(archive, opf_root, directory, manifest),
        lambda: _find_epub_guide_cover_image(archive, opf_root, directory, items),
        lambda: _find_epub_wrapper_cover_image(archive, directory, items),
        lambda: _find_named_epub_manifest_cover(archive, directory, items),
    ]
    for strategy in strategies:
        result = strategy()
        if result:
            return result
    return None


def _epub_member(directory: str, href: str) -> str:
    parts = urlsplit(href)
    path = posixpath.normpath(posixpath.join(directory, unquote(parts.path)))
    if parts.scheme or parts.netloc or path.startswith(("/", "../")) or path in {".", ".."}:
        raise ValueError("EPUB contains a reference outside its archive.")
    return path


@dataclass
class EpubDocument:
    id: str
    name: str
    content: bytes
    is_navigation: bool


@dataclass
class EpubBook:
    spine: list[EpubDocument]
    toc: list[tuple[str, str]]
    title: Optional[str]
    author: Optional[str]
    cover: Optional[tuple[str, bytes]]


def _read_epub_toc(
    archive: zipfile.ZipFile, directory: str, item: dict[str, str]
) -> list[tuple[str, str]]:
    try:
        path = _epub_member(directory, item["href"])
        data = archive.read(path)
    except (KeyError, ValueError):
        return []

    if item.get("media-type") == "application/x-dtbncx+xml":
        try:
            root = ET.fromstring(data)
        except ET.ParseError:
            return []
        links = [
            (
                point.findtext("./{*}navLabel/{*}text", ""),
                content.get("src", ""),
            )
            for point in root.findall(".//{*}navMap//{*}navPoint")
            for content in point.findall("./{*}content")
        ]
    else:
        soup = BeautifulSoup(data, "html.parser")
        nav = next(
            (nav for nav in soup.find_all("nav") if "toc" in nav.get("epub:type", "").split()),
            None,
        )
        if nav is None:
            nav = soup.find("nav", attrs={"role": "doc-toc"})
        links = [] if nav is None else [
            (link.get_text(" ", strip=True), link["href"]) for link in nav.find_all("a", href=True)
        ]

    entries = []
    for title, href in links:
        if not href:
            continue
        resource, separator, fragment = href.partition("#")
        try:
            target = _epub_member(posixpath.dirname(path), resource) if resource else path
        except ValueError:
            continue
        entries.append((title, target + separator + fragment))
    return entries


def _read_epub(source_path: Path) -> EpubBook:
    with zipfile.ZipFile(source_path) as archive:
        opf, directory, manifest, items = _read_epub_package(archive)
        spine = opf.find("./{*}spine")
        if spine is None:
            raise ValueError("EPUB reading order was not found.")

        documents = []
        for entry in spine.findall("./{*}itemref"):
            item_id = entry.get("idref", "")
            item = manifest.get(item_id)
            visited = set()
            while item and item.get("media-type") not in {"application/xhtml+xml", "text/html"}:
                fallback = item.get("fallback")
                if fallback in visited:
                    break
                visited.add(fallback)
                item = manifest.get(fallback)
            if not item or item.get("media-type") not in {"application/xhtml+xml", "text/html"}:
                continue
            path = _epub_member(directory, item["href"])
            try:
                raw = archive.read(path)
            except KeyError:
                continue
            is_nav = "nav" in item.get("properties", "").split()
            documents.append(EpubDocument(item["id"], path, raw, is_nav))

        if not any(not document.is_navigation for document in documents):
            raise ValueError("EPUB has no readable documents in its reading order.")

        navigation = next((item for item in items if "nav" in item.get("properties", "").split()), {})
        toc = _read_epub_toc(archive, directory, navigation)
        if not toc:
            ncx = manifest.get(spine.get("toc", "")) or next(
                (item for item in items if item.get("media-type") == "application/x-dtbncx+xml"), {},
            )
            toc = _read_epub_toc(archive, directory, ncx)

        metadata = []
        for name in ("title", "creator"):
            value = opf.findtext(f"./{{*}}metadata/{{http://purl.org/dc/elements/1.1/}}{name}", "")
            metadata.append(" ".join(value.split()) or None)
        cover = _find_epub_archive_cover(archive, opf, directory, manifest, items)
    return EpubBook(documents, toc, *metadata, cover or _companion_cover_art(source_path))


EPUB_STRUCTURED_START = "<<<AUDIOBOOK_STRUCTURED_CHAPTER_START>>>"
EPUB_STRUCTURED_BODY = "<<<AUDIOBOOK_STRUCTURED_CHAPTER_BODY>>>"
EPUB_STRUCTURED_END = "<<<AUDIOBOOK_STRUCTURED_CHAPTER_END>>>"

EPUB_MAJOR_TITLE_PATTERN = re.compile(
    r"^(?:"
    r"(?:chapter|part|book|stave)\s+"
    r"(?:[IVXLCDM]+|\d+|"
    r"one|two|three|four|five|six|seven|eight|nine|ten|"
    r"eleven|twelve|thirteen|fourteen|fifteen|sixteen|"
    r"seventeen|eighteen|nineteen|twenty)\b"
    r"|"
    r"[IVXLCDM]+\.\s+\S+"
    r")",
    re.I,
)


def _clean_epub_anchor_title(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _is_epub_major_title(title: str) -> bool:
    return bool(EPUB_MAJOR_TITLE_PATTERN.match(_clean_epub_anchor_title(title)))


def _build_epub_anchor_chapters(book: EpubBook) -> Optional[list[dict[str, Any]]]:
    toc_entries = book.toc

    if not toc_entries:
        return None

    major_entries: list[dict[str, Any]] = []

    for index, (title, href) in enumerate(toc_entries):
        title = _clean_epub_anchor_title(title)
        if not title or not href or not _is_epub_major_title(title):
            continue

        document_name, separator, fragment = href.partition("#")

        if not separator or not fragment:
            continue

        major_entries.append(
            {
                "toc_index": index,
                "label": title,
                "document": document_name,
                "fragment": unquote(fragment),
            }
        )

    if len(major_entries) < 3:
        return None

    counts_by_document: dict[str, int] = {}

    for entry in major_entries:
        key = posixpath.normpath(entry["document"])
        counts_by_document[key] = counts_by_document.get(key, 0) + 1

    if max(counts_by_document.values(), default=0) < 2:
        return None

    chapters: list[dict[str, Any]] = []

    for entry in major_entries:
        subtitle = None
        subtitle_fragment = None
        next_index = entry["toc_index"] + 1

        if next_index < len(toc_entries):
            next_title, next_href = toc_entries[next_index]

            if next_title and next_href and not _is_epub_major_title(next_title):
                next_document, separator, next_fragment = next_href.partition("#")
                same_document = posixpath.normpath(unquote(next_document)) == posixpath.normpath(
                    entry["document"]
                )
                obvious_nonchapter = bool(
                    re.search(
                        r"project\s+gutenberg|contents|illustrations|characters|preface|license",
                        next_title,
                        re.I,
                    )
                )

                if separator and next_fragment and same_document and not obvious_nonchapter:
                    subtitle = _clean_epub_anchor_title(next_title)
                    subtitle_fragment = unquote(next_fragment)

        title = entry["label"] + (" - " + subtitle if subtitle else "")

        chapters.append(
            {
                "title": title,
                "label": entry["label"],
                "subtitle": subtitle,
                "document": entry["document"],
                "fragment": entry["fragment"],
                "body_fragment": subtitle_fragment or entry["fragment"],
            }
        )

    return chapters


def _read_epub_anchor_spine_documents(book: EpubBook) -> list[dict[str, str]]:
    documents = []
    for item in book.spine:
        identity = f"{item.id} {item.name}".lower()
        if item.is_navigation or any(
            token in identity for token in ("coverpage", "toc.xhtml", "pg-footer", "gutenberg-license")
        ):
            continue
        # Beautiful Soup detects XHTML encodings without rewriting the markup or anchor offsets.
        raw = UnicodeDammit(item.content, is_html=True).unicode_markup
        if raw:
            documents.append({"name": item.name, "raw": raw})
    return documents


def _epub_document_matches(spine_name: str, toc_name: str) -> bool:
    spine_norm = posixpath.normpath(spine_name)
    toc_norm = posixpath.normpath(toc_name)

    return spine_norm == toc_norm or posixpath.basename(spine_norm) == posixpath.basename(toc_norm)


def _find_epub_fragment_position(raw: str, fragment: str) -> Optional[int]:
    pattern = re.compile(
        r"""\bid\s*=\s*["']""" + re.escape(fragment) + r"""["']""",
        re.I,
    )
    match = pattern.search(raw)

    if not match:
        return None

    tag_start = raw.rfind("<", 0, match.start())
    return tag_start if tag_start >= 0 else match.start()


def _locate_epub_anchor_chapters(
    chapters: list[dict[str, Any]],
    spine_documents: list[dict[str, str]],
) -> Optional[list[dict[str, Any]]]:
    located: list[dict[str, Any]] = []

    for chapter in chapters:
        for document_index, document in enumerate(spine_documents):
            if not _epub_document_matches(document["name"], chapter["document"]):
                continue

            position = _find_epub_fragment_position(document["raw"], chapter["fragment"])

            if position is None:
                continue

            body_position = _find_epub_fragment_position(
                document["raw"],
                chapter["body_fragment"],
            )

            located.append(
                {
                    **chapter,
                    "document_index": document_index,
                    "position": position,
                    "body_position": body_position if body_position is not None else position,
                }
            )
            break

    if len(located) < 3 or len(located) / len(chapters) < 0.75:
        return None

    located.sort(key=lambda item: (item["document_index"], item["position"]))
    return located


def _epub_anchor_html_to_text(html: str) -> str:
    soup = BeautifulSoup(html, "html.parser")

    for unwanted in soup(["script", "style"]):
        unwanted.decompose()

    text = soup.get_text("\n", strip=True)
    lines = [re.sub(r"\s+", " ", line).strip() for line in text.splitlines()]
    return "\n".join(line for line in lines if line)


def _slice_epub_spine_stream(
    spine_documents: list[dict[str, str]],
    start_doc: int,
    start_pos: int,
    end_doc: int,
    end_pos: int,
) -> str:
    if start_doc == end_doc:
        return spine_documents[start_doc]["raw"][start_pos:end_pos]

    pieces = [spine_documents[start_doc]["raw"][start_pos:]]

    for document_index in range(start_doc + 1, end_doc):
        pieces.append(spine_documents[document_index]["raw"])

    pieces.append(spine_documents[end_doc]["raw"][:end_pos])
    return "\n".join(pieces)


def _clean_epub_anchor_body(chapter: dict[str, Any], body_text: str) -> str:
    removable = {_clean_epub_anchor_title(chapter["label"]).casefold()}

    if chapter["subtitle"]:
        removable.add(_clean_epub_anchor_title(chapter["subtitle"]).casefold())

    cleaned_lines = []

    for line_index, line in enumerate(body_text.splitlines()):
        normalised = _clean_epub_anchor_title(line).casefold()

        if line_index < 8 and normalised in removable:
            continue

        cleaned_lines.append(line)

    return "\n".join(cleaned_lines).strip()


def _render_epub_anchor_structure(
    located: list[dict[str, Any]],
    spine_documents: list[dict[str, str]],
) -> str:
    first = located[0]
    front_html = _slice_epub_spine_stream(
        spine_documents,
        0,
        0,
        first["document_index"],
        first["position"],
    )
    front_text = _epub_anchor_html_to_text(front_html)

    start_marker = re.search(
        r"\*{3}\s*START OF THE PROJECT GUTENBERG EBOOK.*?\*{3}",
        front_text,
        re.I,
    )

    if start_marker:
        front_text = front_text[start_marker.end() :].strip()

    output_parts = [front_text] if front_text else []

    for index, chapter in enumerate(located):
        start_doc = chapter["document_index"]
        start_pos = chapter["body_position"]

        if index + 1 < len(located):
            next_chapter = located[index + 1]
            end_doc = next_chapter["document_index"]
            end_pos = next_chapter["position"]
        else:
            end_doc = len(spine_documents) - 1
            end_pos = len(spine_documents[end_doc]["raw"])

        chapter_html = _slice_epub_spine_stream(
            spine_documents,
            start_doc,
            start_pos,
            end_doc,
            end_pos,
        )
        body_text = _clean_epub_anchor_body(
            chapter,
            _epub_anchor_html_to_text(chapter_html),
        )

        output_parts.extend(
            [
                EPUB_STRUCTURED_START,
                chapter["title"],
                EPUB_STRUCTURED_BODY,
                body_text,
                EPUB_STRUCTURED_END,
            ]
        )

    return "\n\n".join(part for part in output_parts if part).strip()


def _extract_epub_multi_anchor_structure(
    book: EpubBook,
) -> Optional[tuple[str, list[str]]]:
    """Use reliable TOC anchors as chapter boundaries across EPUB spine documents."""

    chapters = _build_epub_anchor_chapters(book)

    if not chapters:
        return None

    spine_documents = _read_epub_anchor_spine_documents(book)

    if not spine_documents:
        return None

    located = _locate_epub_anchor_chapters(chapters, spine_documents)

    if not located:
        return None

    text = _render_epub_anchor_structure(located, spine_documents)

    if not text:
        return None

    details = [
        "EPUB chapter detection: TOC anchor structural mode",
        f"EPUB structurally identified chapters: {len(located)}",
        f"EPUB document items read: {len(spine_documents)}",
        "EPUB navigation/contents items skipped: structural TOC boundaries used",
        "EPUB extraction method: multi-document TOC anchor stream",
    ]

    return text, details


def _build_epub_toc_map(book: EpubBook) -> dict[str, list[str]]:
    toc_by_document: dict[str, list[str]] = {}
    for title, href in book.toc:
        cleaned_title = _clean_epub_anchor_title(title)
        if cleaned_title and href:
            toc_by_document.setdefault(href.split("#", 1)[0], []).append(cleaned_title)
    return toc_by_document


def _read_epub_spine_documents(
    book: EpubBook,
    toc_by_document: dict[str, list[str]],
) -> tuple[list[dict[str, Any]], int]:
    """Extract readable XHTML spine documents and classify obvious non-chapters."""

    documents: list[dict[str, Any]] = []
    nav_items_skipped = 0

    for item in book.spine:
        if item.is_navigation:
            nav_items_skipped += 1
            continue
        soup = BeautifulSoup(item.content, "html.parser")
        for unwanted in soup(["script", "style", "nav"]):
            unwanted.decompose()
        name = item.name
        item_id = item.id
        raw_text = soup.get_text("\n", strip=True)
        lines = [
            re.sub(r"\s+", " ", line).strip() for line in raw_text.splitlines() if line.strip()
        ]
        text = "\n".join(lines).strip()

        if not text:
            continue

        if epub_is_nav_or_toc(item, text):
            nav_items_skipped += 1
            continue

        headings = []

        for tag_name in ["h1", "h2", "h3"]:
            for tag in soup.find_all(tag_name):
                value = re.sub(r"\s+", " ", tag.get_text(" ", strip=True)).strip()

                if value:
                    headings.append(value)

        html_heading = choose_best_epub_heading(headings)
        combined_identity = f"{item_id} {name}".lower()

        obvious_nonchapter = any(
            token in combined_identity
            for token in [
                "cover",
                "titlepage",
                "title-page",
                "copyright",
                "colophon",
                "pg-header",
                "pg-footer",
                "license",
            ]
        )

        heading_sample = " ".join(headings[:3]).lower()

        if any(
            phrase in heading_sample
            for phrase in [
                "table of contents",
                "contents",
                "full project gutenberg",
                "project gutenberg ebook",
            ]
        ):
            obvious_nonchapter = True

        documents.append(
            {
                "name": name,
                "id": item_id,
                "text": text,
                "words": len(text.split()),
                "toc_titles": toc_by_document.get(name, []),
                "html_heading": html_heading,
                "obvious_nonchapter": obvious_nonchapter,
            }
        )

    return documents, nav_items_skipped


def _strong_epub_chapter_documents(
    documents: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Return documents that strongly represent one complete chapter each."""

    strong_documents = [
        document
        for document in documents
        if not document["obvious_nonchapter"]
        and document["words"] >= 80
        and len(document["toc_titles"]) == 1
    ]

    meaningful_words = sum(
        document["words"] for document in documents if not document["obvious_nonchapter"]
    )
    strong_words = sum(document["words"] for document in strong_documents)

    if (
        len(strong_documents) >= 3
        and meaningful_words > 0
        and strong_words / meaningful_words >= 0.60
    ):
        return strong_documents

    return []


def _render_epub_spine_text(
    documents: list[dict[str, Any]],
    strong_documents: list[dict[str, Any]],
) -> tuple[str, list[str]]:
    """Render either structured chapter markers or heading-fallback spine text."""

    parts: list[str] = []
    details: list[str] = []

    if strong_documents:
        strong_ids = {id(document) for document in strong_documents}
        first_strong_seen = False

        for document in documents:
            if id(document) not in strong_ids:
                if not first_strong_seen:
                    parts.append(document["text"])
                continue

            first_strong_seen = True
            heading = document["toc_titles"][0] or document["html_heading"] or "Untitled Chapter"
            heading = re.sub(r"\s+", " ", heading).strip()

            parts.extend(
                [
                    "<<<AUDIOBOOK_STRUCTURED_CHAPTER_START>>>",
                    heading,
                    "<<<AUDIOBOOK_STRUCTURED_CHAPTER_BODY>>>",
                    document["text"],
                    "<<<AUDIOBOOK_STRUCTURED_CHAPTER_END>>>",
                ]
            )

        details.append("EPUB chapter detection: strong structural mode")
        details.append(f"EPUB structurally identified chapters: {len(strong_documents)}")
    else:
        for document in documents:
            heading = document["html_heading"]

            if heading and heading.lower() not in document["text"][:300].lower():
                parts.append(heading)

            parts.append(document["text"])

        details.append("EPUB chapter detection: heading fallback mode")

    return "\n\n".join(parts), details


def extract_epub_text(source_path: Path, output_text_path: Path) -> ExtractedSource:
    if BeautifulSoup is None:
        raise RuntimeError(
            "EPUB support needs beautifulsoup4. "
            "Reinstall Audiobook Maker with Homebrew."
        )

    try:
        book = _read_epub(source_path)
    except (KeyError, ET.ParseError, zipfile.BadZipFile) as error:
        raise ValueError("Could not read the EPUB archive or package document.") from error
    metadata_title = book.title
    metadata_author = book.author
    cover_art = book.cover

    details = [
        f"EPUB metadata title found: {'yes' if metadata_title else 'no'}",
        f"EPUB metadata author found: {'yes' if metadata_author else 'no'}",
        f"EPUB cover art found: {'yes' if cover_art else 'no'}",
    ]

    multi_anchor_result = _extract_epub_multi_anchor_structure(book)

    if multi_anchor_result:
        structured_text, structural_details = multi_anchor_result
        details.extend(structural_details)
        output_text_path.write_text(structured_text, encoding="utf-8")

        return ExtractedSource(
            structured_text,
            "EPUB",
            metadata_title,
            metadata_author,
            cover_art,
            details,
        )

    toc_by_document = _build_epub_toc_map(book)
    documents, nav_items_skipped = _read_epub_spine_documents(
        book,
        toc_by_document,
    )
    strong_documents = _strong_epub_chapter_documents(documents)
    text, rendering_details = _render_epub_spine_text(
        documents,
        strong_documents,
    )

    details.extend(rendering_details)
    details.append(f"EPUB document items read: {len(documents)}")
    details.append(f"EPUB navigation/contents items skipped: {nav_items_skipped}")
    details.append("EPUB extraction method: structured spine extraction")

    output_text_path.write_text(text, encoding="utf-8")

    return ExtractedSource(
        clean_text(text),
        "EPUB",
        metadata_title,
        metadata_author,
        cover_art,
        details,
    )


def _find_pdf_cover_art(
    source_path: Path,
) -> Optional[tuple[str, bytes]]:
    """

    Render the first PDF page as cover art.

    Failure is deliberately non-fatal.

    """

    with tempfile.TemporaryDirectory(prefix="audiobook_pdf_cover_") as temp_directory:
        output_base = Path(temp_directory) / "cover"

        try:
            result = subprocess.run(
                [
                    "pdftoppm",
                    "-f",
                    "1",
                    "-l",
                    "1",
                    "-singlefile",
                    "-jpeg",
                    "-jpegopt",
                    "quality=90",
                    "-scale-to",
                    "1600",
                    str(source_path),
                    str(output_base),
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )

        except Exception:
            return None

        if result.returncode != 0:
            return None

        image_path = output_base.with_suffix(".jpg")

        if not image_path.is_file():
            return None

        try:
            data = image_path.read_bytes()

        except Exception:
            return None

        # Reject obviously empty or broken renders.

        if len(data) < 5000 or not data.startswith(b"\xff\xd8\xff"):
            return None

        return "image/jpeg", data


def _find_docx_cover_art(
    source_path: Path,
) -> Optional[tuple[str, bytes]]:
    """

    Find the first image referenced near the beginning of a DOCX.

    Images appearing only after substantial body text are ignored so

    ordinary illustrations are not automatically mistaken for covers.

    """

    import re

    REL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"

    WORD_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"

    def mime_for_name(
        name: str,
    ) -> Optional[str]:

        suffix = Path(name).suffix.lower()

        if suffix in {
            ".jpg",
            ".jpeg",
        }:
            return "image/jpeg"

        if suffix == ".png":
            return "image/png"

        return None

    def valid_image(
        mime: str,
        data: bytes,
    ) -> bool:

        if mime == "image/jpeg":
            return data.startswith(b"\xff\xd8\xff")

        if mime == "image/png":
            return data.startswith(b"\x89PNG\r\n\x1a\n")

        return False

    try:
        with zipfile.ZipFile(
            source_path,
            "r",
        ) as archive:
            document_xml = archive.read("word/document.xml")

            relationships_xml = archive.read("word/_rels/document.xml.rels")

            document_root = ET.fromstring(document_xml)

            relationships_root = ET.fromstring(relationships_xml)

            relationship_targets = {}

            for relationship in relationships_root:
                relationship_id = relationship.attrib.get("Id")

                target = relationship.attrib.get("Target")

                if relationship_id and target:
                    relationship_targets[relationship_id] = target

            words_before_image = 0

            chosen_relationship = None

            for element in document_root.iter():
                if element.tag == ("{" + WORD_NS + "}t"):
                    words_before_image += len(
                        re.findall(
                            r"\S+",
                            element.text or "",
                        )
                    )

                if words_before_image > 250:
                    break

                relationship_id = element.attrib.get("{" + REL_NS + "}embed")

                if relationship_id:
                    chosen_relationship = relationship_id

                    break

            if not chosen_relationship:
                return None

            target = relationship_targets.get(chosen_relationship)

            if not target:
                return None

            image_path = posixpath.normpath(
                posixpath.join(
                    "word",
                    target,
                )
            )

            mime = mime_for_name(image_path)

            if not mime:
                return None

            try:
                data = archive.read(image_path)

            except Exception:
                return None

            if not data or not valid_image(
                mime,
                data,
            ):
                return None

            return mime, data

    except Exception:
        return None


def _cover_with_fallback(
    source_path: Path,
    native_cover: Optional[tuple[str, bytes]],
    native_description: str,
) -> tuple[
    Optional[tuple[str, bytes]],
    str,
]:
    """

    Prefer a same-name companion image, then use source-native artwork.

    """

    companion = _companion_cover_art(source_path)

    if companion:
        return (
            companion,
            "companion image",
        )

    if native_cover:
        return (
            native_cover,
            native_description,
        )

    return None, "none"


def extract_source_text(
    source_path: Path,
    book_title: str,
    extracted_text_dir: Path,
) -> ExtractedSource:

    extracted_text_dir.mkdir(
        parents=True,
        exist_ok=True,
    )

    output_text_path = extracted_text_dir / f"{safe_filename(book_title)}.txt"

    suffix = source_path.suffix.lower()

    if suffix == ".pdf":
        raw = extract_pdf_text(
            source_path,
            output_text_path,
        )

        native_cover = _find_pdf_cover_art(source_path)

        cover_art, cover_source = _cover_with_fallback(
            source_path,
            native_cover,
            "PDF page 1",
        )

        return ExtractedSource(
            clean_text(raw),
            "PDF",
            None,
            None,
            cover_art,
            [("Cover art source: " + cover_source)],
        )

    if suffix == ".txt":
        raw = extract_txt_text(
            source_path,
            output_text_path,
        )

        cover_art, cover_source = _cover_with_fallback(
            source_path,
            None,
            "",
        )

        return ExtractedSource(
            clean_text(raw),
            "TXT",
            None,
            None,
            cover_art,
            [("Cover art source: " + cover_source)],
        )

    if suffix == ".docx":
        raw = extract_docx_text(
            source_path,
            output_text_path,
        )

        native_cover = _find_docx_cover_art(source_path)

        cover_art, cover_source = _cover_with_fallback(
            source_path,
            native_cover,
            "DOCX early document image",
        )

        return ExtractedSource(
            clean_text(raw),
            "DOCX",
            None,
            None,
            cover_art,
            [("Cover art source: " + cover_source)],
        )

    if suffix == ".epub":
        return extract_epub_text(
            source_path,
            output_text_path,
        )

    raise RuntimeError("Unsupported file type: " + source_path.suffix)
