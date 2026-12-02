import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest.mock import patch

from freelancer_bot.exchanges.http import FetchError, fetch_text
from freelancer_bot.exchanges.rss import RssExchange

RSS_1251 = (
    '<?xml version="1.0" encoding="windows-1251"?><rss version="2.0"><channel>'
    "<item><title>Телеграм бот</title><link>http://x/projects/9/a.html</link>"
    "<description>Python</description></item></channel></rss>"
).encode("cp1251")


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/rss":
            self._send(200, RSS_1251, "application/rss+xml")
        elif self.path == "/html1251":
            body = '<html><head><meta charset="windows-1251"></head>Привет</html>'.encode("cp1251")
            self._send(200, body, "text/html")
        else:
            self._send(403, b"denied", "text/plain")

    def _send(self, code, body, content_type):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class HttpTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        self.addCleanup(self.server.shutdown)
        self.addCleanup(self.server.server_close)
        # Прокси из окружения не должен мешать локальным запросам.
        patcher = patch.dict("os.environ", {"NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1"})
        patcher.start()
        self.addCleanup(patcher.stop)

    async def test_sniffs_charset_from_meta(self):
        self.assertIn("Привет", await fetch_text(f"{self.base}/html1251"))

    async def test_http_error_becomes_fetch_error(self):
        with self.assertRaises(FetchError):
            await fetch_text(f"{self.base}/blocked")

    async def test_rss_exchange_end_to_end_with_cp1251(self):
        exchange = RssExchange("t", "T", [f"{self.base}/rss"], r"/projects/(\d+)")
        listings = await exchange.fetch_listings()
        self.assertEqual([(i.external_id, i.title) for i in listings], [(9, "Телеграм бот")])

    async def test_all_feeds_failing_raises(self):
        exchange = RssExchange("t", "T", [f"{self.base}/nope"], r"(\d+)")
        with self.assertRaises(FetchError):
            await exchange.fetch_listings()


if __name__ == "__main__":
    unittest.main()
