import json
import unittest
from unittest.mock import AsyncMock, patch

from freelancer_bot.exchanges.base import Listing, id_from_url, stable_id
from freelancer_bot.exchanges.htmltools import extract_block_text, extract_links, extract_meta, html_to_text
from freelancer_bot.exchanges.kwork import KworkExchange, parse_state_data
from freelancer_bot.exchanges.linklist import LinkListExchange
from freelancer_bot.exchanges.rss import parse_feed
import re

RSS = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>FL</title>
<item>
  <title><![CDATA[Нужен Telegram бот для записи клиентов]]></title>
  <link>https://www.fl.ru/projects/5012345/nuzhen-telegram-bot.html</link>
  <description><![CDATA[<p>Python, aiogram.<br/>Бюджет 30&nbsp;000 руб.</p>]]></description>
  <pubDate>Tue, 01 Dec 2026 10:15:00 +0300</pubDate>
</item>
<item>
  <title>Логотип для кофейни</title>
  <link>https://www.fl.ru/projects/5012300/logo.html</link>
  <description>Нарисовать логотип</description>
  <pubDate>Tue, 01 Dec 2026 09:00:00 +0300</pubDate>
</item>
</channel></rss>""".encode()

ATOM = """<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <entry><title>Парсер сайта</title><link href="https://example.com/projects/77/x"/>
  <summary>&lt;b&gt;Нужен парсер&lt;/b&gt;</summary><updated>2026-12-01T10:00:00Z</updated></entry>
</feed>""".encode()

LIST_HTML = """
<ul>
 <li><article><a href="/tasks/111">Разработать телеграм бот для магазина</a>
     <a href="/tasks/111#comments">12 откликов</a></article></li>
 <li><article><a href="https://freelance.habr.com/tasks/222?x=1">Парсер маркетплейса на Python</a></article></li>
 <li><a href="/tasks/111/responses">Отклики</a><a href="/categories/dev">Разработка</a></li>
</ul>"""

TASK_HTML = """<html><head><title>Заказ</title>
<meta property="og:description" content="Короткое описание из meta"></head>
<body><div class="sidebar">Похожие: smm</div>
<div class="task__description wide"><p>Нужен бот.</p><div>вложенный <b>блок</b></div><p>Python и aiogram</p></div>
<div>после блока</div></body></html>"""


class HtmlToolsTest(unittest.TestCase):
    def test_html_to_text_strips_tags_and_scripts(self):
        text = html_to_text("<p>Привет<br>мир</p><script>var a=1</script><div>ещё&nbsp;строка</div>")
        self.assertEqual(text, "Привет\nмир\nещё строка")

    def test_extract_links_resolves_relative_and_drops_fragment(self):
        links = extract_links(LIST_HTML, "https://freelance.habr.com/tasks")
        self.assertIn(("https://freelance.habr.com/tasks/111", "Разработать телеграм бот для магазина"), links)
        self.assertIn(("https://freelance.habr.com/tasks/111", "12 откликов"), links)

    def test_extract_block_text_handles_nesting_and_stops(self):
        text = extract_block_text(TASK_HTML, ["task__description"])
        self.assertIn("Нужен бот.", text)
        self.assertIn("вложенный блок", text)
        self.assertIn("Python и aiogram", text)
        self.assertNotIn("после блока", text)
        self.assertNotIn("smm", text)

    def test_extract_meta(self):
        meta = extract_meta(TASK_HTML)
        self.assertEqual(meta["og:description"], "Короткое описание из meta")
        self.assertEqual(meta["title"], "Заказ")


class RssTest(unittest.TestCase):
    def test_parse_rss_items(self):
        items = parse_feed(RSS, "fl.ru", re.compile(r"/projects/(\d+)"))
        self.assertEqual([i.external_id for i in items], [5012345, 5012300])
        self.assertEqual(items[0].title, "Нужен Telegram бот для записи клиентов")
        self.assertIn("Python, aiogram.", items[0].description)
        self.assertIn("Бюджет 30 000 руб.", items[0].description)
        self.assertIsNotNone(items[0].published)

    def test_parse_atom_entries(self):
        items = parse_feed(ATOM, "x", re.compile(r"/projects/(\d+)"))
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].external_id, 77)
        self.assertEqual(items[0].description, "Нужен парсер")
        self.assertIsNotNone(items[0].published)

    def test_invalid_xml_raises(self):
        from freelancer_bot.exchanges.http import FetchError

        with self.assertRaises(FetchError):
            parse_feed(b"<html>captcha", "x", re.compile(r"(\d+)"))


class LinkListTest(unittest.IsolatedAsyncioTestCase):
    def make(self):
        return LinkListExchange(
            "habr", "Habr", ["https://freelance.habr.com/tasks"], r"^/tasks/(\d+)/?$",
            description_classes=("task__description",),
        )

    def test_parse_list_dedupes_and_picks_longest_title_shortest_url(self):
        listings = self.make().parse_list(LIST_HTML, "https://freelance.habr.com/tasks")
        self.assertEqual([item.external_id for item in listings], [111, 222])
        self.assertEqual(listings[0].title, "Разработать телеграм бот для магазина")
        self.assertEqual(listings[0].url, "https://freelance.habr.com/tasks/111")
        self.assertEqual(listings[1].url, "https://freelance.habr.com/tasks/222?x=1")

    async def test_enrich_prefers_css_block_then_meta(self):
        exchange = self.make()
        listing = Listing("habr", 111, "Разработать телеграм бот", "https://freelance.habr.com/tasks/111")
        with patch("freelancer_bot.exchanges.linklist.fetch_text", AsyncMock(return_value=TASK_HTML)):
            enriched = await exchange.enrich(listing)
        self.assertIn("Python и aiogram", enriched.description)

        plain = TASK_HTML.replace("task__description", "other")
        with patch("freelancer_bot.exchanges.linklist.fetch_text", AsyncMock(return_value=plain)):
            enriched = await exchange.enrich(listing)
        self.assertEqual(enriched.description, "Короткое описание из meta")

    async def test_enrich_replaces_too_short_title(self):
        html = '<title>Нормальный заголовок заказа</title>'
        listing = Listing("habr", 1, "12", "https://x/tasks/1")
        with patch("freelancer_bot.exchanges.linklist.fetch_text", AsyncMock(return_value=html)):
            enriched = await self.make().enrich(listing)
        self.assertEqual(enriched.title, "Нормальный заголовок заказа")


class KworkTest(unittest.TestCase):
    STATE = {
        "wantsListData": {"pagination": {"data": [
            {"id": 3001, "name": "Бот для Telegram", "description": "Нужен <b>бот</b> на Python", "priceLimit": "15000.00"},
            {"id": 3002, "name": "Парсер", "description": "Парсинг сайта", "priceLimit": 0},
        ]}},
        "user": {"id": 1, "name": "me"},
    }

    def html(self):
        return f"<script>window.stateData={json.dumps(self.STATE, ensure_ascii=False)};</script>"

    def test_parse_state_data(self):
        items = parse_state_data(self.html(), "kwork")
        self.assertEqual([i.external_id for i in items], [3001, 3002])
        self.assertEqual(items[0].url, "https://kwork.ru/projects/3001/view")
        self.assertEqual(items[0].description, "Нужен бот на Python")
        self.assertEqual(items[0].budget, "до 15 000 ₽")
        self.assertEqual(items[1].budget, "")

    def test_falls_back_to_links_without_state(self):
        exchange = KworkExchange("kwork", "Kwork", ["https://kwork.ru/projects"], r"^/projects/(\d+)")
        html = '<a href="/projects/4001/view">Сделать телеграм бота для магазина</a>'
        items = exchange.parse_list(html, "https://kwork.ru/projects")
        self.assertEqual([i.external_id for i in items], [4001])


class BaseTest(unittest.TestCase):
    def test_ids(self):
        pattern = re.compile(r"/projects/(\d+)")
        self.assertEqual(id_from_url("https://a/projects/42/x", pattern), 42)
        fallback = id_from_url("https://a/no-id", pattern)
        self.assertEqual(fallback, stable_id("https://a/no-id"))
        self.assertTrue(0 <= fallback < 2**63)

    def test_listing_texts(self):
        item = Listing("x", 1, "Заголовок", "u", description="Описание", budget="10 ₽")
        self.assertEqual(item.match_text, "Заголовок\nОписание")
        self.assertTrue(item.display_text.endswith("Бюджет: 10 ₽"))


if __name__ == "__main__":
    unittest.main()
