from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from datetime import datetime
from email.utils import parsedate_to_datetime
from typing import Iterable, Optional

from .base import Exchange, Listing, clip, id_from_url
from .htmltools import html_to_text
from .http import FetchError, fetch

ATOM = "{http://www.w3.org/2005/Atom}"
CONTENT = "{http://purl.org/rss/1.0/modules/content/}"


def _text(element: Optional[ET.Element]) -> str:
    return (element.text or "").strip() if element is not None else ""


def _parse_date(value: str) -> Optional[datetime]:
    value = value.strip()
    if not value:
        return None
    try:
        return parsedate_to_datetime(value)  # RSS: RFC 822
    except (TypeError, ValueError):
        pass
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))  # Atom: ISO 8601
    except ValueError:
        return None


def parse_feed(xml_bytes: bytes, exchange_key: str, id_pattern: "re.Pattern[str]") -> list[Listing]:
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError as exc:
        raise FetchError(f"Feed is not valid XML: {exc}") from exc

    listings: list[Listing] = []
    for item in list(root.iter("item")) + list(root.iter(f"{ATOM}entry")):
        title = html_to_text(_text(item.find("title")) or _text(item.find(f"{ATOM}title")))

        link = _text(item.find("link"))
        if not link:
            atom_link = item.find(f"{ATOM}link")
            if atom_link is not None:
                link = (atom_link.get("href") or "").strip()
        if not link:
            link = _text(item.find("guid"))
        if not link or not title:
            continue

        raw_description = (
            _text(item.find("description"))
            or _text(item.find(f"{CONTENT}encoded"))
            or _text(item.find(f"{ATOM}summary"))
            or _text(item.find(f"{ATOM}content"))
        )
        published = _parse_date(
            _text(item.find("pubDate")) or _text(item.find(f"{ATOM}published")) or _text(item.find(f"{ATOM}updated"))
        )

        listings.append(
            Listing(
                exchange=exchange_key,
                external_id=id_from_url(link, id_pattern),
                title=title,
                url=link,
                description=clip(html_to_text(raw_description), 2500),
                published=published,
            )
        )
    return listings


class RssExchange(Exchange):
    """Биржа с RSS/Atom-лентой (описание приходит сразу, догружать нечего)."""

    def __init__(
        self,
        key: str,
        title: str,
        feed_urls: Iterable[str],
        id_pattern: str,
        *,
        enabled: bool = True,
        max_items: int = 40,
    ) -> None:
        super().__init__(key, title, enabled=enabled)
        self.feed_urls = tuple(feed_urls)
        self.id_pattern = re.compile(id_pattern)
        self.max_items = max_items

    async def fetch_listings(self) -> list[Listing]:
        merged: dict[int, Listing] = {}
        errors: list[str] = []
        for url in self.feed_urls:
            try:
                result = await fetch(url)
            except FetchError as exc:
                errors.append(str(exc))
                continue
            for listing in parse_feed(result.body, self.key, self.id_pattern):
                merged.setdefault(listing.external_id, listing)

        if not merged and errors:
            raise FetchError("; ".join(errors))

        listings = list(merged.values())
        if all(item.published for item in listings):
            listings.sort(key=lambda item: item.published.timestamp(), reverse=True)  # type: ignore[union-attr]
        return listings[: self.max_items]
