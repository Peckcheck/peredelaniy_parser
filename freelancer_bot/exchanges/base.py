from __future__ import annotations

import hashlib
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime
from typing import Optional


@dataclass(frozen=True)
class Listing:
    """Один заказ на бирже в унифицированном виде."""

    exchange: str
    external_id: int
    title: str
    url: str
    description: str = ""
    budget: str = ""
    published: Optional[datetime] = None

    @property
    def match_text(self) -> str:
        """Текст, который проверяет фильтр (без бюджета и служебных полей)."""
        return "\n".join(part for part in (self.title, self.description) if part)

    @property
    def display_text(self) -> str:
        """Текст, который сохраняется как лид и показывается в уведомлении."""
        parts = [self.title, self.description]
        if self.budget:
            parts.append(f"Бюджет: {self.budget}")
        return "\n".join(part for part in parts if part)


def stable_id(value: str) -> int:
    """Детерминированный положительный int64 из строки (если в URL нет числового id)."""
    digest = hashlib.blake2b(value.encode("utf-8"), digest_size=8).digest()
    return int.from_bytes(digest, "big") & 0x7FFFFFFFFFFFFFFF


def id_from_url(url: str, pattern: "re.Pattern[str]") -> int:
    match = pattern.search(url)
    if match:
        try:
            return int(match.group(1))
        except (IndexError, ValueError):
            pass
    return stable_id(url)


def clip(text: str, limit: int) -> str:
    text = text.strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


class Exchange(ABC):
    """Источник заказов — биржа. Наследники реализуют fetch_listings()."""

    def __init__(self, key: str, title: str, *, enabled: bool = True) -> None:
        self.key = key
        self.title = title
        self.enabled = enabled

    @abstractmethod
    async def fetch_listings(self) -> list[Listing]:
        """Свежие заказы, новые сверху. Бросает FetchError при сетевых проблемах."""

    async def enrich(self, listing: Listing) -> Listing:
        """Догрузить описание (например, со страницы заказа). По умолчанию — ничего."""
        return listing

    def __repr__(self) -> str:  # pragma: no cover - отладочный вывод
        return f"<{type(self).__name__} {self.key}>"
