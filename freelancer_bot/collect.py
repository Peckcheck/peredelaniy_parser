"""Одноразовый сбор заказов для GitHub Actions: python -m freelancer_bot.collect
Пишет docs/data/leads.json (для веб-панели) и state.json (что уже видели)."""
from __future__ import annotations

import asyncio
import json
import os
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from .exchanges import enabled_exchanges
from .filters import match_text
from .monitor import ExchangePoller

MAX_LEADS, MAX_SEEN = 500, 1500


def _load(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


class JsonState:
    """Тот же интерфейс, что у Storage, но в JSON-файле."""

    def __init__(self, path: Path) -> None:
        self.path, self.data = path, _load(path, {})

    def seen_count(self, source):
        return len(self.data.get(source, []))

    def unseen_ids(self, source, ids):
        seen = set(self.data.get(source, []))
        return {i for i in ids if i not in seen}

    def mark_seen(self, source, ids):
        items = self.data.setdefault(source, [])
        items.extend(i for i in ids if i not in items)
        self.data[source] = items[-MAX_SEEN:]

    def save(self):
        self.path.write_text(json.dumps(self.data), encoding="utf-8")


def notify(topic: str, leads: list[dict]) -> None:
    for lead in leads[:5]:
        body = f"{lead['title']}\n{lead['url']}".encode("utf-8")
        request = urllib.request.Request(
            f"https://ntfy.sh/{topic}", data=body, headers={"Title": "New lead", "Click": lead["url"]}
        )
        try:
            urllib.request.urlopen(request, timeout=15).close()
        except OSError as exc:
            print(f"ntfy failed: {exc}")


async def run(data_dir: Path) -> list[dict]:
    data_dir.mkdir(parents=True, exist_ok=True)
    state = JsonState(data_dir / "state.json")
    new: list[dict] = []
    now = datetime.now(timezone.utc).isoformat()

    async def handler(exchange, listing):
        match = match_text(listing.match_text)
        if match.accepted:
            new.append({
                "id": f"{exchange.key}:{listing.external_id}", "source": exchange.title,
                "title": listing.title, "text": listing.display_text[:1500], "url": listing.url,
                "score": match.score, "keywords": list(match.matched_keywords),
                "date": (listing.published or datetime.now(timezone.utc)).isoformat(), "added": now,
            })
        return True

    poller = ExchangePoller(enabled_exchanges(), state, handler, send_catch_up=True, catch_up_limit=25)
    fresh_sources = set()
    for exchange in poller.exchanges:
        if state.seen_count(f"exchange:{exchange.key}") == 0:
            fresh_sources.add(exchange.title)  # первый запуск биржи — без пушей
        try:
            await poller.poll_once(exchange)
        except Exception as exc:  # одна биржа не должна ломать остальные
            print(f"{exchange.key}: {exc}")

    old = _load(data_dir / "leads.json", {}).get("leads", [])
    leads = sorted(new, key=lambda item: item["date"], reverse=True) + old
    (data_dir / "leads.json").write_text(
        json.dumps({"updated": now, "leads": leads[:MAX_LEADS]}, ensure_ascii=False), encoding="utf-8"
    )
    state.save()
    topic = os.getenv("NTFY_TOPIC", "").strip()
    pushes = [item for item in new if item["source"] not in fresh_sources]
    if topic and pushes:
        notify(topic, pushes)
    print(f"new leads: {len(new)}")
    return new


if __name__ == "__main__":
    asyncio.run(run(Path(os.getenv("DATA_DIR", "docs/data"))))
