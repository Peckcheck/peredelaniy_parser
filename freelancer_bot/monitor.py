from __future__ import annotations

import asyncio
import logging
import random
from typing import Awaitable, Callable, Iterable

from .exchanges import Exchange, FetchError, Listing
from .filters import STOP_WORDS, find_terms
from .storage import Storage

LOGGER = logging.getLogger("freelancer_bot.exchanges")

# Возвращает True, если заказ обработан (отклонён фильтром или доставлен),
# и False, если его нужно попробовать снова на следующем опросе.
ListingHandler = Callable[[Exchange, Listing], Awaitable[bool]]

MAX_BACKOFF = 1800
DETAIL_DELAY = 1.0
MAX_ENRICH_ATTEMPTS = 3


class ExchangePoller:
    def __init__(
        self,
        exchanges: Iterable[Exchange],
        storage: Storage,
        handler: ListingHandler,
        *,
        interval: int = 300,
        send_catch_up: bool = True,
        catch_up_limit: int = 25,
        fetch_details: bool = True,
    ) -> None:
        self.exchanges = list(exchanges)
        self.storage = storage
        self.handler = handler
        self.interval = interval
        self.send_catch_up = send_catch_up
        self.catch_up_limit = catch_up_limit
        self.fetch_details = fetch_details
        self._enrich_failures: dict[tuple[str, int], int] = {}

    async def run(self) -> None:
        tasks = [asyncio.create_task(self._loop(exchange)) for exchange in self.exchanges]
        try:
            await asyncio.gather(*tasks)
        finally:
            for task in tasks:
                task.cancel()

    async def _loop(self, exchange: Exchange) -> None:
        failures = 0
        # Небольшой разброс, чтобы биржи не опрашивались одновременно.
        await asyncio.sleep(random.uniform(0, 10))
        while True:
            try:
                processed = await self.poll_once(exchange)
                if failures:
                    LOGGER.info("%s is back online", exchange.key)
                failures = 0
                LOGGER.debug("%s: processed %s new listings", exchange.key, processed)
                delay = self.interval
            except asyncio.CancelledError:
                raise
            except FetchError as exc:
                failures += 1
                delay = min(MAX_BACKOFF, self.interval * 2 ** min(failures, 5))
                LOGGER.warning("%s: fetch failed (%s), retry in %ss", exchange.key, exc, delay)
            except Exception:  # парсер одной биржи не должен ронять остальных
                failures += 1
                delay = min(MAX_BACKOFF, self.interval * 2 ** min(failures, 5))
                LOGGER.exception("%s: unexpected error, retry in %ss", exchange.key, delay)
            await asyncio.sleep(delay * random.uniform(0.9, 1.1))

    async def poll_once(self, exchange: Exchange) -> int:
        source_key = f"exchange:{exchange.key}"
        listings = await exchange.fetch_listings()
        if not listings:
            LOGGER.warning("%s: no listings parsed — вёрстка/RSS могли измениться", exchange.key)
            return 0

        first_run = self.storage.seen_count(source_key) == 0
        unseen = self.storage.unseen_ids(source_key, (item.external_id for item in listings))
        fresh = [item for item in listings if item.external_id in unseen]

        if first_run:
            # Первый запуск: не заваливаем чат всей лентой.
            to_process = fresh[: self.catch_up_limit] if self.send_catch_up else []
            skipped = [item.external_id for item in fresh if item not in to_process]
            self.storage.mark_seen(source_key, skipped)
            fresh = to_process

        processed = 0
        for listing in reversed(fresh):  # старые первыми, чтобы уведомления шли по порядку
            if await self._process(exchange, source_key, listing):
                processed += 1
        return processed

    async def _process(self, exchange: Exchange, source_key: str, listing: Listing) -> bool:
        # Стоп-слово в заголовке — окончательный отказ, страницу заказа не грузим.
        if find_terms(listing.title, STOP_WORDS):
            self.storage.mark_seen(source_key, [listing.external_id])
            return False

        if self.fetch_details:
            attempt_key = (source_key, listing.external_id)
            try:
                listing = await exchange.enrich(listing)
                await asyncio.sleep(DETAIL_DELAY)
            except FetchError as exc:
                attempts = self._enrich_failures.get(attempt_key, 0) + 1
                self._enrich_failures[attempt_key] = attempts
                if attempts < MAX_ENRICH_ATTEMPTS:
                    LOGGER.warning("%s: details for %s failed (%s), will retry", exchange.key, listing.url, exc)
                    return False
                LOGGER.warning("%s: giving up on details for %s", exchange.key, listing.url)
            self._enrich_failures.pop(attempt_key, None)

        handled = await self.handler(exchange, listing)
        if handled:
            self.storage.mark_seen(source_key, [listing.external_id])
        return handled
