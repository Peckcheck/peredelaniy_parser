import tempfile
import unittest
from pathlib import Path

from freelancer_bot.exchanges import Exchange, FetchError, Listing
from freelancer_bot.monitor import ExchangePoller
from freelancer_bot.storage import Storage


class FakeExchange(Exchange):
    def __init__(self, listings, enrich_error=False):
        super().__init__("fake", "Fake")
        self.listings = listings
        self.enrich_error = enrich_error
        self.enriched = []

    async def fetch_listings(self):
        return list(self.listings)

    async def enrich(self, listing):
        self.enriched.append(listing.external_id)
        if self.enrich_error:
            raise FetchError("boom")
        return listing


def make_listing(item_id, title="Нужен телеграм бот"):
    return Listing("fake", item_id, title, f"https://fake/{item_id}")


class PollerTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.storage = Storage(Path(self._tmp.name) / "db.sqlite3")
        self.addCleanup(self.storage.close)
        self.handled = []
        self.handler_result = True

    async def handler(self, exchange, listing):
        self.handled.append(listing.external_id)
        return self.handler_result

    def poller(self, exchange, **kwargs):
        options = dict(send_catch_up=True, catch_up_limit=25, fetch_details=False)
        options.update(kwargs)
        return ExchangePoller([exchange], self.storage, self.handler, **options)

    async def test_first_run_without_catch_up_only_marks_seen(self):
        exchange = FakeExchange([make_listing(2), make_listing(1)])
        poller = self.poller(exchange, send_catch_up=False)

        await poller.poll_once(exchange)
        self.assertEqual(self.handled, [])

        exchange.listings = [make_listing(3)] + exchange.listings
        await poller.poll_once(exchange)
        self.assertEqual(self.handled, [3])

    async def test_catch_up_limit_and_order_oldest_first(self):
        exchange = FakeExchange([make_listing(3), make_listing(2), make_listing(1)])
        poller = self.poller(exchange, catch_up_limit=2)

        await poller.poll_once(exchange)
        self.assertEqual(self.handled, [2, 3])  # id=1 вне лимита, помечен просмотренным

        self.handled.clear()
        await poller.poll_once(exchange)
        self.assertEqual(self.handled, [])

    async def test_failed_delivery_is_retried(self):
        exchange = FakeExchange([make_listing(1)])
        poller = self.poller(exchange)
        self.handler_result = False
        await poller.poll_once(exchange)
        await poller.poll_once(exchange)
        self.assertEqual(self.handled, [1, 1])

        self.handler_result = True
        await poller.poll_once(exchange)
        await poller.poll_once(exchange)
        self.assertEqual(self.handled, [1, 1, 1])

    async def test_stop_word_in_title_skips_details_and_handler(self):
        exchange = FakeExchange([make_listing(1, "SMM специалист для телеграм бота")])
        poller = self.poller(exchange, fetch_details=True)
        await poller.poll_once(exchange)
        self.assertEqual(exchange.enriched, [])
        self.assertEqual(self.handled, [])
        self.assertEqual(self.storage.unseen_ids("exchange:fake", [1]), set())

    async def test_enrich_failures_retry_then_fall_back(self):
        import freelancer_bot.monitor as monitor

        monitor.DETAIL_DELAY = 0
        exchange = FakeExchange([make_listing(1)], enrich_error=True)
        poller = self.poller(exchange, fetch_details=True)
        await poller.poll_once(exchange)
        await poller.poll_once(exchange)
        self.assertEqual(self.handled, [])
        await poller.poll_once(exchange)  # третья попытка — отдаём без описания
        self.assertEqual(self.handled, [1])

    async def test_empty_listing_is_not_an_error(self):
        exchange = FakeExchange([])
        self.assertEqual(await self.poller(exchange).poll_once(exchange), 0)


if __name__ == "__main__":
    unittest.main()
