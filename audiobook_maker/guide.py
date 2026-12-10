"""The user guides, shown as pages of the web interface.

The Markdown files stay the only copy: the guides in ``docs`` (installed as
``audiobook_maker/docs``), the changelog, and the README, which is read from the
package metadata once installed. Links between them are rewritten to point at the matching page, and
links to other files in the repository go to the project's source on GitHub.
"""

import posixpath
import re
from functools import lru_cache
from html import escape
from importlib import metadata
from importlib.resources import files as package_files
from pathlib import Path
from typing import NamedTuple, Optional
from urllib.parse import urlsplit

from markdown_it import MarkdownIt

SOURCE_URL = "https://github.com/sitinox/audiobook-maker/blob/main/"


class GuidePage(NamedTuple):
    slug: str
    source: str  # path in the repository
    label: str


PAGES = (
    GuidePage("", "docs/web-interface.md", "Web interface guide"),
    GuidePage("app", "README.md", "Install and convert"),
    GuidePage("command-line", "docs/command-line.md", "Command-line guide"),
    GuidePage("migration", "docs/migration.md", "Switch from 1.x"),
    GuidePage("changelog", "CHANGELOG.md", "Changelog"),
)
_BY_SOURCE = {page.source: page for page in PAGES}
_BY_SOURCE["audiobook_maker/CHANGELOG.md"] = _BY_SOURCE["CHANGELOG.md"]
_BY_SLUG = {page.slug: page for page in PAGES}


def page_url(page: GuidePage) -> str:
    return "/guide" + (f"/{page.slug}" if page.slug else "")


def _read_readme() -> str:
    # In a source checkout the README sits beside the package; once installed,
    # it is the package's long description.
    checkout = Path(__file__).resolve().parent.parent / "README.md"
    if checkout.is_file():
        return checkout.read_text(encoding="utf-8")
    info = metadata.metadata("audiobook-maker")
    return info.get_payload() or info.get("Description", "")


def _read_source(source: str) -> str:
    if source == "README.md":
        return _read_readme()
    if source == "CHANGELOG.md":
        return package_files("audiobook_maker").joinpath(source).read_text(encoding="utf-8")
    # A guide in docs/: from the checkout, or from the installed package.
    checkout = Path(__file__).resolve().parent.parent / source
    if checkout.is_file():
        return checkout.read_text(encoding="utf-8")
    name = source.split("/", 1)[1]
    return package_files("audiobook_maker.docs").joinpath(name).read_text(encoding="utf-8")


def _rewrite_link(href: str, source: str) -> str:
    parts = urlsplit(href)
    if parts.scheme or parts.netloc or not parts.path:
        return href  # external, mailto: or an anchor on this page
    target = posixpath.normpath(posixpath.join(posixpath.dirname(source), parts.path))
    anchor = f"#{parts.fragment}" if parts.fragment else ""
    page = _BY_SOURCE.get(target)
    if page is not None:
        return page_url(page) + anchor
    return SOURCE_URL + target + anchor


def _slugify(text: str) -> str:
    # The same anchors GitHub gives headings, so #links work in both places.
    text = re.sub(r"[^\w\- ]", "", text.strip().lower())
    return text.replace(" ", "-")


def _markdown() -> MarkdownIt:
    # Raw HTML in the docs is escaped, and markdown-it refuses javascript: links.
    return MarkdownIt("commonmark", {"html": False}).enable("table")


class RenderedPage(NamedTuple):
    title: str
    body: str


def render_markdown(text: str, source: str) -> RenderedPage:
    md = _markdown()
    tokens = md.parse(text)
    title = ""
    used: dict[str, int] = {}
    for index, token in enumerate(tokens):
        if token.type == "heading_open":
            heading = tokens[index + 1].content
            if token.tag == "h1" and not title:
                title = heading
            slug = _slugify(heading)
            count = used.get(slug, 0)
            used[slug] = count + 1
            token.attrSet("id", f"{slug}-{count}" if count else slug)
        for child in token.children or ():
            if child.type == "link_open":
                child.attrSet("href", _rewrite_link(str(child.attrGet("href") or ""), source))
    return RenderedPage(title, md.renderer.render(tokens, md.options, {}))


def _navigation(current: GuidePage) -> str:
    items = []
    for page in PAGES:
        mark = ' aria-current="page"' if page is current else ""
        items.append(f'<li><a href="{page_url(page)}"{mark}>{escape(page.label)}</a></li>')
    return "\n        ".join(items)


def render_page(slug: str, version: str) -> Optional[bytes]:
    """The complete HTML page for a guide, or None when there is no such page."""
    # Only real pages reach the cache, so unknown addresses cannot fill it.
    page = _BY_SLUG.get(slug)
    return None if page is None else _render(page, version)


@lru_cache(maxsize=None)
def _render(page: "GuidePage", version: str) -> bytes:
    rendered = render_markdown(_read_source(page.source), page.source)
    title = rendered.title or page.label
    if title != "Audiobook Maker":
        title += " · Audiobook Maker"
    template = package_files("audiobook_maker").joinpath("web_static", "guide.html")
    return (
        template.read_text(encoding="utf-8")
        .replace("{{title}}", escape(title))
        .replace("{{navigation}}", _navigation(page))
        .replace("{{source}}", escape(SOURCE_URL + page.source))
        .replace("{{version}}", escape(version))
        .replace("{{content}}", rendered.body)
        .encode("utf-8")
    )
