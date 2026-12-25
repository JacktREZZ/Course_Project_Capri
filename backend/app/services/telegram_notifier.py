"""Send notification messages to Telegram through the official Bot API (``sendMessage``).

Quick start::

    async with TelegramNotifier(bot_token="123456:ABC...", chat_id=123456789) as tg:
        await tg.send("*Report ready* :white_check_mark:")

Markdown
--------
Messages are sent as MarkdownV2, which is strict: every reserved character in *dynamic* text
must be escaped, so run any interpolated value through :func:`escape_markdown_v2`. If Telegram
still rejects the formatting ("can't parse entities"), which happens easily with AI-generated
text, the message is automatically re-sent as plain text, so a notification is never lost to a
stray underscore.

Design notes
------------
* Async (``httpx``).
* Retries network errors, 5xx and 429 (honouring ``retry_after``); never retries 4xx
  mistakes such as a bad token or an unknown chat.
* Messages over Telegram's 4096-character limit are split on line/space boundaries.
* The bot token is a secret and it is part of the request URL, so it is redacted from our
  logs, error messages and the ``httpx`` request log line.
"""

from __future__ import annotations

import asyncio
import logging
import random
import re
from types import TracebackType
from typing import Any

import httpx

logger = logging.getLogger("telegram_notifier")
logger.addHandler(logging.NullHandler())  # library etiquette: the application configures logging

API_BASE = "https://api.telegram.org"
MAX_MESSAGE_LENGTH = 4096  # Telegram's hard limit for the text of one message
MAX_RETRY_WAIT = 30.0  # if Telegram asks us to wait longer than this (HTTP 429), give up instead
_TOKEN_RE = re.compile(r"^\d+:[A-Za-z0-9_-]+$")
_MD_V2_SPECIAL = re.compile(r"([_*\[\]()~`>#+\-=|{}.!\\])")


# --------------------------------------------------------------------------- exceptions


class TelegramError(Exception):
    """Base class for every error raised by this module."""

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class TelegramAuthError(TelegramError):
    """The bot token is invalid or revoked (HTTP 401/404). Not retryable."""


class TelegramRequestError(TelegramError):
    """Telegram rejected the request (HTTP 400/403/...): unknown chat, bot blocked, bad text.

    Not retryable. ``description`` is Telegram's own explanation.
    """

    def __init__(self, message: str, *, status_code: int | None, description: str) -> None:
        super().__init__(message, status_code=status_code)
        self.description = description

    @property
    def is_parse_error(self) -> bool:
        return self.status_code == 400 and "can't parse entities" in self.description.lower()


class TelegramRateLimitError(TelegramError):
    """Flood control (HTTP 429). ``retry_after`` is how many seconds Telegram asks us to wait."""

    def __init__(self, message: str, *, retry_after: float) -> None:
        super().__init__(message, status_code=429)
        self.retry_after = retry_after


class TelegramNetworkError(TelegramError):
    """Could not reach Telegram (DNS, connection, timeout) or got an unusable response."""


class _Retryable(Exception):
    """Internal signal: this attempt failed in a way that is worth retrying after ``delay``."""

    def __init__(self, error: TelegramError, delay: float) -> None:
        super().__init__(str(error))
        self.error = error
        self.delay = delay


# --------------------------------------------------------------------------- helpers


def escape_markdown_v2(text: str) -> str:
    """Escape every character MarkdownV2 treats as special. Use it on dynamic values."""
    return _MD_V2_SPECIAL.sub(r"\\\1", text)


def split_message(text: str, limit: int = MAX_MESSAGE_LENGTH) -> list[str]:
    """Split ``text`` into chunks of at most ``limit`` characters.

    Prefers breaking at a newline, then at a space, and only hard-cuts as a last resort.
    """
    if limit < 1:
        raise ValueError("limit must be >= 1")
    chunks: list[str] = []
    rest = text
    while len(rest) > limit:
        cut = rest.rfind("\n", 0, limit)
        if cut < limit // 2:
            cut = rest.rfind(" ", 0, limit)
        if cut < limit // 2:
            cut = limit
        chunks.append(rest[:cut].rstrip())
        rest = rest[cut:].lstrip("\n ")
    if rest.strip():
        chunks.append(rest)
    return chunks


_redacted_tokens: set[str] = set()


class _RedactTokenFilter(logging.Filter):
    """httpx logs 'POST https://api.telegram.org/bot<TOKEN>/sendMessage' at INFO. Hide it."""

    def __init__(self, token: str) -> None:
        super().__init__()
        self._token = token

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        if self._token in message:
            record.msg, record.args = message.replace(self._token, "***"), None
        return True


def _protect_token_in_httpx_logs(token: str) -> None:
    if token not in _redacted_tokens:
        _redacted_tokens.add(token)
        logging.getLogger("httpx").addFilter(_RedactTokenFilter(token))


def protect_secret_in_httpx_logs(secret: str) -> None:
    """Redact ``secret`` (an API key embedded in a URL) from httpx's request log lines."""
    _protect_token_in_httpx_logs(secret)


# --------------------------------------------------------------------------- notifier


class TelegramNotifier:
    """Async client that sends text notifications to one Telegram chat.

    Args:
        bot_token: Token from @BotFather, e.g. ``"123456789:AAH..."``.
        chat_id: Numeric chat id (``123456789``, ``-100...`` for groups/channels) or a public
            channel username (``"@mychannel"``).
        timeout: Seconds to wait for Telegram per request.
        max_retries: Extra attempts after the first for retryable failures (0 = never retry).
        client: Optional pre-built ``httpx.AsyncClient`` (shared pool, or a mock in tests).
            When given, the caller owns it and :meth:`aclose` will not close it.
    """

    def __init__(
        self,
        bot_token: str,
        chat_id: int | str,
        *,
        timeout: float = 10.0,
        max_retries: int = 3,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        if not _TOKEN_RE.match(bot_token or ""):
            raise ValueError("bot_token looks invalid; expected '<digits>:<letters/digits/_/->'")
        if chat_id is None or str(chat_id).strip() == "":
            raise ValueError("chat_id must not be empty")
        if max_retries < 0:
            raise ValueError("max_retries must be >= 0")

        self._token = bot_token
        self._chat_id = chat_id
        self._max_retries = max_retries
        self._url = f"{API_BASE}/bot{bot_token}/sendMessage"
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(timeout=httpx.Timeout(timeout))
        _protect_token_in_httpx_logs(bot_token)

    # -- lifecycle ---------------------------------------------------------------------

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def __aenter__(self) -> TelegramNotifier:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.aclose()

    # -- public API --------------------------------------------------------------------

    async def send(self, message_text: str) -> list[int]:
        """Send ``message_text`` and return the Telegram ``message_id`` of each message sent.

        Long text is split into several messages (hence a list). Raises a
        :class:`TelegramError` subclass on failure.
        """
        if not message_text or not message_text.strip():
            raise ValueError("message_text must not be empty")

        chunks = split_message(message_text)
        ids = [await self._send_chunk(chunk) for chunk in chunks]
        logger.info("Telegram notification sent (%d message(s), %d chars)", len(ids), len(message_text))
        return ids

    # -- internals ---------------------------------------------------------------------

    async def _send_chunk(self, text: str) -> int:
        try:
            return await self._post(text, markdown=True)
        except TelegramRequestError as exc:
            if exc.is_parse_error:
                logger.warning("Telegram rejected the MarkdownV2 formatting; resending as plain text")
                return await self._post(text, markdown=False)
            raise

    async def _post(self, text: str, markdown: bool) -> int:
        payload: dict[str, Any] = {
            "chat_id": self._chat_id,
            "text": text,
            "link_preview_options": {"is_disabled": True},
        }
        if markdown:
            payload["parse_mode"] = "MarkdownV2"

        attempt = 0
        while True:
            attempt += 1
            try:
                return await self._attempt(payload, attempt)
            except _Retryable as retry:
                if attempt > self._max_retries:
                    raise retry.error from None
                logger.warning(
                    "Telegram send failed (%s); retry %d/%d in %.1fs",
                    retry.error, attempt, self._max_retries, retry.delay,
                )
                await asyncio.sleep(retry.delay)

    async def _attempt(self, payload: dict[str, Any], attempt: int) -> int:
        """One HTTP round-trip. Returns the message_id on success.

        Raises ``_Retryable`` for failures worth another try, or a final ``TelegramError``
        for failures that can never succeed (bad token, unknown chat, ...).
        """
        backoff = 0.5 * 2 ** (attempt - 1) + random.uniform(0, 0.25)

        try:
            resp = await self._client.post(self._url, json=payload)
        except httpx.HTTPError as exc:
            # str(exc) may embed the URL (and so the token): redact it and don't chain it.
            detail = self._redact(f"{type(exc).__name__}: {exc}")
            raise _Retryable(TelegramNetworkError(f"Could not reach Telegram ({detail})"), backoff) from None

        try:
            body = resp.json()
            if not isinstance(body, dict):
                raise ValueError("not a JSON object")
        except ValueError:
            err = TelegramNetworkError(
                f"Unexpected response from Telegram (HTTP {resp.status_code}, not JSON)",
                status_code=resp.status_code,
            )
            if resp.status_code >= 500:
                raise _Retryable(err, backoff) from None
            raise err from None

        if body.get("ok") is True:
            return int(body["result"]["message_id"])

        code = int(body.get("error_code", resp.status_code))
        description = str(body.get("description", "unknown error"))

        if code == 429:
            wait = float(body.get("parameters", {}).get("retry_after", 1))
            err = TelegramRateLimitError(f"Rate limited by Telegram; retry after {wait:g}s", retry_after=wait)
            if wait > MAX_RETRY_WAIT:
                raise err  # asked to wait longer than we are willing to block
            raise _Retryable(err, wait + 0.1)
        if code >= 500:
            raise _Retryable(TelegramError(f"Telegram server error {code}: {description}", status_code=code), backoff)
        if code in (401, 404):
            raise TelegramAuthError(f"Telegram rejected the bot token ({code}: {description})", status_code=code)
        raise TelegramRequestError(f"Telegram error {code}: {description}", status_code=code, description=description)

    def _redact(self, text: str) -> str:
        return text.replace(self._token, "***")
