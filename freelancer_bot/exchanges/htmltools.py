"""Минимальные HTML-утилиты на стандартной библиотеке (без bs4)."""
from __future__ import annotations

import re
from html.parser import HTMLParser
from typing import Iterable
from urllib.parse import urldefrag, urljoin

_VOID = {
    "area", "base", "br", "col", "embed", "hr", "img", "input",
    "link", "meta", "param", "source", "track", "wbr",
}
_SKIP = {"script", "style", "noscript", "template", "svg"}
_BLOCK = {
    "p", "div", "li", "br", "tr", "section", "article", "ul", "ol", "table",
    "h1", "h2", "h3", "h4", "h5", "h6", "blockquote",
}


def collapse_text(text: str) -> str:
    lines = (re.sub(r"[ \t\xa0]+", " ", line).strip() for line in text.splitlines())
    return "\n".join(line for line in lines if line)


class _TextCollector(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in _SKIP:
            self._skip += 1
        elif tag in _BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in _SKIP:
            self._skip = max(0, self._skip - 1)
        elif tag in _BLOCK:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(data)


def html_to_text(fragment: str) -> str:
    parser = _TextCollector()
    parser.feed(fragment or "")
    parser.close()
    return collapse_text("".join(parser.parts))


class _LinkCollector(HTMLParser):
    def __init__(self, base_url: str) -> None:
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self.links: list[tuple[str, str]] = []
        self._href: str | None = None
        self._text: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag != "a":
            return
        href = dict(attrs).get("href")
        if href and not href.startswith(("javascript:", "mailto:", "tel:", "#")):
            self._flush()
            self._href = urldefrag(urljoin(self.base_url, href.strip()))[0]
            self._text = []

    def handle_endtag(self, tag):
        if tag == "a":
            self._flush()

    def handle_data(self, data):
        if self._href is not None:
            self._text.append(data)

    def _flush(self) -> None:
        if self._href is not None:
            text = re.sub(r"\s+", " ", "".join(self._text)).strip()
            self.links.append((self._href, text))
        self._href = None
        self._text = []

    def close(self) -> None:
        super().close()
        self._flush()


def extract_links(html: str, base_url: str) -> list[tuple[str, str]]:
    """Все <a href> страницы: (абсолютный URL без #fragment, текст ссылки)."""
    parser = _LinkCollector(base_url)
    parser.feed(html or "")
    parser.close()
    return parser.links


class _MetaCollector(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.meta: dict[str, str] = {}
        self._in_title = False
        self._title: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag == "title":
            self._in_title = True
        elif tag == "meta":
            data = dict(attrs)
            key = (data.get("property") or data.get("name") or "").lower()
            content = data.get("content")
            if key and content and key not in self.meta:
                self.meta[key] = content.strip()

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False

    def handle_data(self, data):
        if self._in_title:
            self._title.append(data)


def extract_meta(html: str) -> dict[str, str]:
    """og:*, description, twitter:* и т.п. + ключ 'title' из <title>."""
    parser = _MetaCollector()
    parser.feed(html or "")
    parser.close()
    result = dict(parser.meta)
    title = re.sub(r"\s+", " ", "".join(parser._title)).strip()
    if title:
        result.setdefault("title", title)
    return result


class _BlockCollector(HTMLParser):
    """Текст первого элемента, у которого есть один из заданных CSS-классов."""

    def __init__(self, classes: frozenset[str]) -> None:
        super().__init__(convert_charrefs=True)
        self.classes = classes
        self.parts: list[str] = []
        self._tag: str | None = None
        self._depth = 0
        self._skip = 0
        self.done = False

    def handle_starttag(self, tag, attrs):
        if self.done:
            return
        if self._tag is None:
            element_classes = set((dict(attrs).get("class") or "").split())
            if element_classes & self.classes and tag not in _VOID:
                self._tag = tag
                self._depth = 1
            return
        if tag == self._tag:
            self._depth += 1
        if tag in _SKIP:
            self._skip += 1
        elif tag in _BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if self.done or self._tag is None:
            return
        if tag in _SKIP:
            self._skip = max(0, self._skip - 1)
        elif tag in _BLOCK:
            self.parts.append("\n")
        if tag == self._tag:
            self._depth -= 1
            if self._depth == 0:
                self.done = True

    def handle_data(self, data):
        if self._tag is not None and not self.done and not self._skip:
            self.parts.append(data)


def extract_block_text(html: str, classes: Iterable[str]) -> str:
    wanted = frozenset(classes)
    if not wanted:
        return ""
    parser = _BlockCollector(wanted)
    parser.feed(html or "")
    parser.close()
    return collapse_text("".join(parser.parts))
