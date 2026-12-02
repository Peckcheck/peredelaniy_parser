"""Диагностика биржи без Telegram: python -m freelancer_bot --check-exchange fl.ru"""
from __future__ import annotations

from ..filters import match_text
from .base import Exchange
from .http import FetchError
from .registry import EXCHANGES, get_exchange


async def check_exchange(key: str, *, details: int = 3) -> str:
    exchange: Exchange | None = get_exchange(key)
    if exchange is None:
        known = ", ".join(e.key for e in EXCHANGES)
        return f"Неизвестная биржа '{key}'. Доступные: {known}"

    lines = [f"Биржа: {exchange.title} ({exchange.key})"]
    try:
        listings = await exchange.fetch_listings()
    except FetchError as exc:
        return "\n".join(lines + [f"ОШИБКА загрузки: {exc}"])

    lines.append(f"Найдено заказов: {len(listings)}")
    if not listings:
        lines.append("Пусто: проверьте URL/вёрстку или доступность сайта из вашей сети (антибот, блокировка).")
        return "\n".join(lines)

    for index, listing in enumerate(listings[:5], 1):
        if index <= details:
            try:
                listing = await exchange.enrich(listing)
            except FetchError as exc:
                lines.append(f"  (не удалось загрузить описание: {exc})")
        result = match_text(listing.match_text)
        verdict = "ПРОЙДЕТ" if result.accepted else "не пройдет"
        lines.append(f"{index}. [{verdict}, score {result.score}] {listing.title[:90]}")
        lines.append(f"   {listing.url}")
        lines.append(f"   описание: {len(listing.description)} симв." + (f", бюджет: {listing.budget}" if listing.budget else ""))
    return "\n".join(lines)
