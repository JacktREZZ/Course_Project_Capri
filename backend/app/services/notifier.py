import logging
from abc import ABC, abstractmethod

from app.core.config import Settings
from app.services.telegram_notifier import TelegramNotifier, escape_markdown_v2

logger = logging.getLogger("capri.notifier")


class Notifier(ABC):
    @abstractmethod
    async def send(self, title: str, message: str) -> None:
        """Deliver one notification. Raises on failure: Telegram is the only channel, so callers
        must be able to retry instead of losing the notification."""

    async def aclose(self) -> None:
        """Release resources (open connections). Default: nothing to release."""


class TelegramChannel(Notifier):
    """Delivers notifications to your Telegram chat (raises TelegramError on failure)."""

    def __init__(self, telegram: TelegramNotifier):
        self._telegram = telegram

    async def send(self, title: str, message: str) -> None:
        body = escape_markdown_v2(message)
        # An empty title means "plain message": no bell, no bold heading (used for weather texts).
        text = f"🔔 *{escape_markdown_v2(title)}*\n{body}" if title else body
        await self._telegram.send(text)

    async def aclose(self) -> None:
        await self._telegram.aclose()


def build_notifier(settings: Settings) -> Notifier | None:
    """The Telegram notifier, or None when Telegram is not (correctly) configured.

    Bad config never crashes the app: the caller decides what "no notifier" means.
    """
    if not (settings.telegram_bot_token or settings.telegram_chat_id):
        return None
    try:
        if not (settings.telegram_bot_token and settings.telegram_chat_id):
            raise ValueError("both TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID are required")
        return TelegramChannel(
            # short timeout/retries: a Telegram outage must not stall the background loops
            TelegramNotifier(
                settings.telegram_bot_token,
                settings.telegram_chat_id,
                timeout=8.0,
                max_retries=2,
            )
        )
    except ValueError as exc:
        logger.error("Telegram is misconfigured: %s", exc)
        return None
