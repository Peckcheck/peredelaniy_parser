from __future__ import annotations

import asyncio
import re
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Mapping, Optional

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml,application/rss+xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.5",
    # Без gzip: urllib не распаковывает его сам, а лишняя зависимость не нужна.
    "Accept-Encoding": "identity",
}

MAX_BYTES = 3_000_000
_META_CHARSET_RE = re.compile(rb"charset\s*=\s*[\"']?\s*([A-Za-z0-9_\-]+)", re.IGNORECASE)


class FetchError(RuntimeError):
    """Не удалось получить страницу (сеть, таймаут, HTTP-код, антибот)."""


@dataclass(frozen=True)
class FetchResult:
    url: str
    status: int
    body: bytes
    charset: Optional[str]

    def text(self) -> str:
        encoding = self.charset or "utf-8"
        try:
            return self.body.decode(encoding, errors="replace")
        except LookupError:
            return self.body.decode("utf-8", errors="replace")


def _sniff_charset(body: bytes) -> Optional[str]:
    match = _META_CHARSET_RE.search(body[:4096])
    return match.group(1).decode("ascii", errors="ignore") if match else None


def _fetch_sync(url: str, timeout: float, headers: Optional[Mapping[str, str]]) -> FetchResult:
    request = urllib.request.Request(url, headers={**DEFAULT_HEADERS, **(headers or {})})
    try:
        # urllib сам подхватывает HTTP(S)_PROXY из окружения.
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read(MAX_BYTES + 1)
            charset = response.headers.get_content_charset()
            status = response.status
            final_url = response.geturl()
    except urllib.error.HTTPError as exc:
        raise FetchError(f"HTTP {exc.code} for {url}") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise FetchError(f"{type(exc).__name__} for {url}: {exc}") from exc

    if len(body) > MAX_BYTES:
        body = body[:MAX_BYTES]
    return FetchResult(final_url, status, body, charset or _sniff_charset(body))


async def fetch(
    url: str,
    *,
    timeout: float = 20.0,
    headers: Optional[Mapping[str, str]] = None,
) -> FetchResult:
    return await asyncio.to_thread(_fetch_sync, url, timeout, headers)


async def fetch_text(
    url: str,
    *,
    timeout: float = 20.0,
    headers: Optional[Mapping[str, str]] = None,
) -> str:
    return (await fetch(url, timeout=timeout, headers=headers)).text()
