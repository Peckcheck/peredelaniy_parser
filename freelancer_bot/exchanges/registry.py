"""Список бирж. Правится прямо здесь, как sources.py для каналов."""
from __future__ import annotations

from .base import Exchange
from .kwork import KworkExchange
from .linklist import LinkListExchange
from .rss import RssExchange

EXCHANGES: list[Exchange] = [
    # RSS-лента FL.ru. category=5 — «Программирование», category=-1 — все категории.
    RssExchange(
        "fl.ru",
        "FL.ru",
        feed_urls=("https://www.fl.ru/rss/all.xml?category=5",),
        id_pattern=r"/projects/(\d+)",
    ),
    # У Хабр Фриланса берём ссылки /tasks/<id> со списка и описание со страницы заказа.
    # Чтобы сузить выдачу, откройте на сайте нужный фильтр и вставьте его URL сюда.
    LinkListExchange(
        "habr-freelance",
        "Хабр Фриланс",
        list_urls=("https://freelance.habr.com/tasks",),
        link_pattern=r"^/tasks/(\d+)/?$",
        description_classes=("task__description",),
    ),
    # c=41 — категория «Разработка и IT» на Kwork (проверьте на сайте, если выдача пустая).
    KworkExchange(
        "kwork",
        "Kwork",
        list_urls=("https://kwork.ru/projects?c=41",),
        link_pattern=r"^/projects/(\d+)",
    ),
]


def enabled_exchanges(disabled_keys: frozenset[str] = frozenset()) -> list[Exchange]:
    return [e for e in EXCHANGES if e.enabled and e.key not in disabled_keys]


def get_exchange(key: str) -> Exchange | None:
    return next((e for e in EXCHANGES if e.key == key), None)
