from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import signal
from datetime import datetime, timezone
from typing import Iterable

from telethon import TelegramClient, events
from telethon.errors import RPCError
from telethon.tl.custom.message import Message

from .config import RuntimeConfig
from .exchanges import Exchange, Listing, enabled_exchanges
from .exchanges.check import check_exchange
from .filters import KEYWORDS, STOP_WORDS, match_text
from .formatting import format_lead
from .monitor import ExchangePoller
from .sources import Source, enabled_sources
from .storage import LeadRecord, Storage


LOGGER = logging.getLogger("freelancer_bot")


class LeadBot:
    def __init__(self, config: RuntimeConfig):
        self.config = config
        config.user_session_path.parent.mkdir(parents=True, exist_ok=True)
        config.bot_session_path.parent.mkdir(parents=True, exist_ok=True)
        self.storage = Storage(config.database_path)
        self.sources = enabled_sources()
        self.exchanges = enabled_exchanges(config.exchanges_disabled) if config.exchanges_enabled else []
        self._poller_task: asyncio.Task | None = None
        self.user_client = TelegramClient(
            str(config.user_session_path),
            config.api_id,
            config.api_hash,
        )
        self.bot_client = TelegramClient(
            str(config.bot_session_path),
            config.api_id,
            config.api_hash,
        )

    async def run(self) -> None:
        self._register_bot_commands()

        await self.user_client.start()
        await self.bot_client.start(bot_token=self.config.bot_token)

        if self.config.target_chat_id is not None:
            self.storage.add_subscriber(self.config.target_chat_id)

        active_sources = await self._register_source_handlers()
        LOGGER.info("Monitoring %s Telegram sources", len(active_sources))

        if self.config.send_catch_up and self.config.catch_up_limit > 0:
            await self._catch_up(active_sources)

        if self.exchanges:
            poller = ExchangePoller(
                self.exchanges,
                self.storage,
                self.process_listing,
                interval=self.config.exchange_poll_interval,
                send_catch_up=self.config.send_catch_up,
                catch_up_limit=self.config.catch_up_limit,
                fetch_details=self.config.exchange_fetch_details,
            )
            self._poller_task = asyncio.create_task(poller.run())
            self._poller_task.add_done_callback(self._log_poller_exit)
            LOGGER.info(
                "Polling %s exchanges every %ss: %s",
                len(self.exchanges),
                self.config.exchange_poll_interval,
                ", ".join(exchange.key for exchange in self.exchanges),
            )

        await self._wait_until_stopped()

    @staticmethod
    def _log_poller_exit(task: asyncio.Task) -> None:
        if not task.cancelled() and task.exception() is not None:
            LOGGER.error("Exchange poller crashed", exc_info=task.exception())

    async def shutdown(self) -> None:
        if self._poller_task is not None:
            self._poller_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._poller_task
        await self.user_client.disconnect()
        await self.bot_client.disconnect()
        self.storage.close()

    def _register_bot_commands(self) -> None:
        @self.bot_client.on(events.NewMessage(pattern=r"^/start"))
        async def start(event: events.NewMessage.Event) -> None:
            chat_id = int(event.chat_id)
            self.storage.add_subscriber(chat_id)
            await event.respond(
                "Готово. Этот чат подписан на лиды.\n\n"
                f"Chat ID: <code>{chat_id}</code>\n"
                "Команды: /status, /sources, /keywords, /test текст, /stop",
                parse_mode="html",
            )

        @self.bot_client.on(events.NewMessage(pattern=r"^/stop"))
        async def stop(event: events.NewMessage.Event) -> None:
            self.storage.remove_subscriber(int(event.chat_id))
            await event.respond("Ок, этот чат отписан от уведомлений.")

        @self.bot_client.on(events.NewMessage(pattern=r"^/status"))
        async def status(event: events.NewMessage.Event) -> None:
            stats = self.storage.stats()
            await event.respond(
                "Статус:\n"
                f"- каналов: {len(self.sources)}\n"
                f"- бирж: {len(self.exchanges)}\n"
                f"- подписчиков: {stats['subscribers']}\n"
                f"- лидов в базе: {stats['leads']}\n"
                f"- ожидают повторной отправки: {stats['pending']}"
            )

        @self.bot_client.on(events.NewMessage(pattern=r"^/sources"))
        async def sources(event: events.NewMessage.Event) -> None:
            lines = [f"{index}. {source.handle} — {source.title}" for index, source in enumerate(self.sources, 1)]
            exchange_lines = [f"- {exchange.title} ({exchange.key})" for exchange in self.exchanges]
            text = "Активные источники:\n" + "\n".join(lines)
            if exchange_lines:
                text += "\n\nБиржи:\n" + "\n".join(exchange_lines)
            await event.respond(text)

        @self.bot_client.on(events.NewMessage(pattern=r"^/keywords"))
        async def keywords(event: events.NewMessage.Event) -> None:
            keyword_preview = ", ".join(list(KEYWORDS.keys())[:35])
            stop_preview = ", ".join(STOP_WORDS[:35])
            await event.respond(
                "Ключевые слова:\n"
                f"{keyword_preview}\n\n"
                "Стоп-слова:\n"
                f"{stop_preview}"
            )

        @self.bot_client.on(events.NewMessage(pattern=r"^/test(?:\s+(.+))?"))
        async def test_filter(event: events.NewMessage.Event) -> None:
            text = event.pattern_match.group(1)
            if not text:
                await event.respond("Пришли так: /test нужен телеграм бот на Python")
                return

            result = match_text(text)
            if result.accepted:
                await event.respond(
                    f"Пройдет фильтр. Score: {result.score}. Совпало: {', '.join(result.matched_keywords)}"
                )
            else:
                reason = (
                    f"стоп-слова: {', '.join(result.rejected_by)}"
                    if result.rejected_by
                    else f"score ниже порога: {result.score}"
                )
                await event.respond(f"Не пройдет фильтр: {reason}")

    async def _register_source_handlers(self) -> list[tuple[Source, object]]:
        active: list[tuple[Source, object]] = []
        for source in self.sources:
            try:
                entity = await self.user_client.get_entity(source.handle)
            except (ValueError, RPCError) as exc:
                LOGGER.warning("Could not resolve %s: %s", source.handle, exc)
                continue

            active.append((source, entity))

            @self.user_client.on(events.NewMessage(chats=entity))
            async def on_message(event: events.NewMessage.Event, source: Source = source) -> None:
                await self._process_message(source, event.message)

        return active

    async def _catch_up(self, active_sources: Iterable[tuple[Source, object]]) -> None:
        buffered: list[tuple[datetime, Source, Message]] = []
        for source, entity in active_sources:
            try:
                async for message in self.user_client.iter_messages(entity, limit=self.config.catch_up_limit):
                    message_date = message.date or datetime.now(timezone.utc)
                    buffered.append((message_date, source, message))
            except RPCError as exc:
                LOGGER.warning("Could not catch up %s: %s", source.handle, exc)

        for _, source, message in sorted(buffered, key=lambda item: item[0]):
            await self._process_message(source, message)

    async def _process_message(self, source: Source, message: Message) -> None:
        text = message.message or ""
        if not text.strip():
            return

        match = match_text(text)
        if not match.accepted:
            return

        link = f"https://t.me/{source.username}/{message.id}"
        message_date = (message.date or datetime.now(timezone.utc)).isoformat()
        lead = LeadRecord(
            source=source.handle,
            message_id=int(message.id),
            link=link,
            text=text,
            score=match.score,
            keywords=match.matched_keywords,
            message_date=message_date,
        )

        await self._deliver_lead(source, lead)

    async def process_listing(self, exchange: Exchange, listing: Listing) -> bool:
        """Обработчик заказов с бирж. True — заказ закрыт, False — повторить позже."""
        match = match_text(listing.match_text)
        if not match.accepted:
            return True

        lead = LeadRecord(
            source=f"exchange:{exchange.key}",
            message_id=listing.external_id,
            link=listing.url,
            text=listing.display_text,
            score=match.score,
            keywords=match.matched_keywords,
            message_date=(listing.published or datetime.now(timezone.utc)).isoformat(),
        )
        source = Source(handle=exchange.key, title=exchange.title, reason="")
        return await self._deliver_lead(source, lead)

    async def _deliver_lead(self, source: Source, lead: LeadRecord) -> bool:
        if not self.storage.record_or_should_retry(lead):
            return True

        subscribers = self.storage.subscribers()
        if not subscribers:
            LOGGER.warning("Lead matched, but no subscribers are configured yet: %s", lead.link)
            return False

        body = format_lead(source, lead)
        delivered = False
        for chat_id in subscribers:
            try:
                await self.bot_client.send_message(chat_id, body, parse_mode="html", link_preview=False)
                delivered = True
            except RPCError as exc:
                LOGGER.warning("Could not deliver lead to %s: %s", chat_id, exc)

        if delivered:
            self.storage.mark_notified(lead.source, lead.message_id)
            LOGGER.info("Delivered lead from %s message %s", source.handle, lead.message_id)
        return delivered

    async def _wait_until_stopped(self) -> None:
        stop_event = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, stop_event.set)
            except NotImplementedError:
                pass
        await stop_event.wait()


async def run_app() -> None:
    config = RuntimeConfig.from_env()
    logging.basicConfig(
        level=getattr(logging, config.log_level, logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    app = LeadBot(config)
    try:
        await app.run()
    finally:
        await app.shutdown()


def cli() -> None:
    parser = argparse.ArgumentParser(description="Monitor Telegram freelance sources and deliver leads.")
    parser.add_argument("--check-filter", help="Check a text against the current keyword filter.")
    parser.add_argument(
        "--check-exchange",
        metavar="KEY",
        help="Fetch one exchange (fl.ru, habr-freelance, kwork) and show what the parser sees.",
    )
    args = parser.parse_args()

    if args.check_exchange:
        print(asyncio.run(check_exchange(args.check_exchange)))
        return

    if args.check_filter:
        result = match_text(args.check_filter)
        print(result)
        return

    asyncio.run(run_app())
