"""Minimal Telegram Bot API client (https://core.telegram.org/bots/api). The token never leaves this module in logs."""
from __future__ import annotations

from time import perf_counter
from typing import Any

import httpx

from agentoodle.config import get_settings

# httpx logs every request URL at INFO, and a Bot API URL contains the bot token: never let it reach the logs.
import logging as _logging  # noqa: E402

_logging.getLogger("httpx").setLevel(_logging.WARNING)
_logging.getLogger("httpcore").setLevel(_logging.WARNING)


class TelegramError(RuntimeError):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class TelegramClient:
    def __init__(self, token: str, base: str | None = None, timeout: float = 30.0) -> None:
        self._token = token.strip()
        self.base = (base or get_settings().telegram_api_base).rstrip("/")
        self.timeout = timeout

    @property
    def host(self) -> str:
        return self.base.split("://", 1)[-1]

    async def call(self, method: str, params: dict[str, Any] | None = None,
                   files: dict[str, tuple[str, bytes, str]] | None = None) -> tuple[Any, float]:
        """Returns (result, latency_ms). Raises TelegramError with the API's description. `files` = multipart upload."""
        started = perf_counter()
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                if files:
                    response = await client.post(f"{self.base}/bot{self._token}/{method}",
                                                 data={k: str(v) for k, v in (params or {}).items()}, files=files)
                else:
                    response = await client.post(f"{self.base}/bot{self._token}/{method}", json=params or {})
        except httpx.HTTPError as exc:
            raise TelegramError(f"Cannot reach Telegram ({self.host}): {type(exc).__name__}") from None
        latency = round((perf_counter() - started) * 1000, 1)
        try:
            data = response.json()
        except ValueError:
            raise TelegramError(f"Telegram returned HTTP {response.status_code} without JSON", response.status_code) from None
        if not data.get("ok"):
            description = str(data.get("description") or f"HTTP {response.status_code}")
            if response.status_code == 409:
                description += " — a webhook is set for this bot; remove it (deleteWebhook) to use polling."
            raise TelegramError(description, response.status_code)
        return data.get("result"), latency

    async def file(self, file_id: str) -> bytes:
        """What somebody sent, as it is."""
        got, _ = await self.call("getFile", {"file_id": file_id})
        try:
            async with httpx.AsyncClient(timeout=120) as client:
                r = await client.get(_file_of(self, got["file_path"]))
        except httpx.HTTPError as exc:                          # its address holds the token: it is never said
            raise TelegramError(f"Cannot fetch the file from Telegram: {type(exc).__name__}") from None
        if r.status_code != 200:
            raise TelegramError(f"Telegram did not give the file (HTTP {r.status_code})", r.status_code)
        return r.content


def _file_of(client: "TelegramClient", path: str) -> str:
    return f"{client.base}/file/bot{client._token}/{path}"


def message_of(update: dict[str, Any]) -> tuple[str, dict[str, Any]] | None:
    for key in ("message", "edited_message", "channel_post", "edited_channel_post"):
        if isinstance(update.get(key), dict):
            return key, update[key]
    return None


def chat_name(chat: dict[str, Any]) -> str:
    if chat.get("title"):
        return str(chat["title"])
    parts = [chat.get("first_name"), chat.get("last_name")]
    name = " ".join(str(p) for p in parts if p)
    return name or (f"@{chat['username']}" if chat.get("username") else str(chat.get("id", "")))


def author_of(message: dict[str, Any]) -> str:
    sender = message.get("from") or message.get("sender_chat") or {}
    if sender.get("username"):
        return f"@{sender['username']}"
    return chat_name(sender) if sender else "unknown"
