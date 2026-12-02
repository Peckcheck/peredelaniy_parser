from __future__ import annotations

import json
import re
from typing import Any, Iterator

from .base import Listing
from .htmltools import html_to_text
from .linklist import LinkListExchange

_STATE_RE = re.compile(r"window\.stateData\s*=\s*")


def _iter_project_dicts(node: Any) -> Iterator[dict]:
    """Ищем в JSON любые словари, похожие на заказ: есть id, название и описание."""
    if isinstance(node, dict):
        has_title = any(key in node for key in ("name", "title"))
        has_text = any(key in node for key in ("description", "desc"))
        if "id" in node and has_title and has_text:
            yield node
            return
        for value in node.values():
            yield from _iter_project_dicts(value)
    elif isinstance(node, list):
        for value in node:
            yield from _iter_project_dicts(value)


def _format_price(raw: Any) -> str:
    try:
        value = int(float(raw))
    except (TypeError, ValueError):
        return ""
    return f"до {value:,} ₽".replace(",", " ") if value > 0 else ""


def parse_state_data(html: str, exchange_key: str) -> list[Listing]:
    match = _STATE_RE.search(html)
    if not match:
        return []
    try:
        state, _ = json.JSONDecoder().raw_decode(html, match.end())
    except ValueError:
        return []

    listings: list[Listing] = []
    seen: set[int] = set()
    for item in _iter_project_dicts(state):
        try:
            project_id = int(item["id"])
        except (TypeError, ValueError):
            continue
        if project_id in seen:
            continue
        seen.add(project_id)

        title = html_to_text(str(item.get("name") or item.get("title") or ""))
        description = html_to_text(str(item.get("description") or item.get("desc") or ""))
        if not title:
            continue
        price = item.get("priceLimit") or item.get("price") or item.get("possible_price_limit")
        listings.append(
            Listing(
                exchange=exchange_key,
                external_id=project_id,
                title=title,
                url=f"https://kwork.ru/projects/{project_id}/view",
                description=description,
                budget=_format_price(price),
            )
        )
    return listings


class KworkExchange(LinkListExchange):
    """Kwork: сначала пробуем JSON из window.stateData (там полное описание),
    если вёрстка изменилась — откатываемся на универсальный разбор ссылок."""

    def parse_list(self, html: str, page_url: str) -> list[Listing]:
        return parse_state_data(html, self.key) or super().parse_list(html, page_url)
