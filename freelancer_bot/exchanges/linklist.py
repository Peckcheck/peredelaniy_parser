from __future__ import annotations

import re
from dataclasses import replace
from typing import Iterable, Mapping, Optional
from urllib.parse import urlparse

from .base import Exchange, Listing, clip, id_from_url
from .htmltools import extract_block_text, extract_links, extract_meta
from .http import FetchError, fetch_text


class LinkListExchange(Exchange):
    """Универсальный парсер бирж без RSS.

    Идея: не завязываться на вёрстку карточек. Берём страницу(ы) со списком заказов,
    находим все ссылки, подходящие под `link_pattern` (в группе 1 — числовой id заказа),
    а описание догружаем со страницы самого заказа (meta description или блок по CSS-классу).
    """

    def __init__(
        self,
        key: str,
        title: str,
        list_urls: Iterable[str],
        link_pattern: str,
        *,
        description_classes: Iterable[str] = (),
        enabled: bool = True,
        max_items: int = 30,
        min_title_len: int = 8,
        headers: Optional[Mapping[str, str]] = None,
    ) -> None:
        super().__init__(key, title, enabled=enabled)
        self.list_urls = tuple(list_urls)
        self.link_pattern = re.compile(link_pattern)
        self.description_classes = tuple(description_classes)
        self.max_items = max_items
        self.min_title_len = min_title_len
        self.headers = dict(headers) if headers else None

    async def fetch_listings(self) -> list[Listing]:
        merged: dict[int, Listing] = {}
        errors: list[str] = []
        for url in self.list_urls:
            try:
                html = await fetch_text(url, headers=self.headers)
            except FetchError as exc:
                errors.append(str(exc))
                continue
            for listing in self.parse_list(html, url):
                merged.setdefault(listing.external_id, listing)

        if not merged and errors:
            raise FetchError("; ".join(errors))
        return list(merged.values())[: self.max_items]

    def parse_list(self, html: str, page_url: str) -> list[Listing]:
        best: dict[int, tuple[str, str]] = {}
        order: list[int] = []
        for href, text in extract_links(html, page_url):
            match = self.link_pattern.search(urlparse(href).path)
            if not match:
                continue
            try:
                external_id = int(match.group(1))
            except (IndexError, ValueError):
                external_id = id_from_url(href, self.link_pattern)

            if external_id not in best:
                order.append(external_id)
                best[external_id] = (href, text)
                continue
            current_url, current_text = best[external_id]
            # Заголовок — самый длинный текст среди ссылок на заказ, URL — самый короткий.
            best[external_id] = (
                href if len(href) < len(current_url) else current_url,
                text if len(text) > len(current_text) else current_text,
            )

        return [
            Listing(exchange=self.key, external_id=item_id, title=best[item_id][1], url=best[item_id][0])
            for item_id in order
        ]

    async def enrich(self, listing: Listing) -> Listing:
        if listing.description:
            return listing

        html = await fetch_text(listing.url, headers=self.headers)
        meta = extract_meta(html)

        description = extract_block_text(html, self.description_classes)
        if not description:
            description = meta.get("og:description") or meta.get("description") or ""

        title = listing.title
        if len(title) < self.min_title_len:
            title = meta.get("og:title") or meta.get("title") or title

        return replace(listing, title=title, description=clip(description, 2500))
