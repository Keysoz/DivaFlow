"""Telegram Bot API client (TASK-PUB-03).

The bot token is part of the request path, so no error message may ever contain
a URL: failures are reported by exception class and Telegram's own description
only. Calls are one-shot; the caller decides what a failure means.
"""

from __future__ import annotations

from collections.abc import Generator
from typing import Any, cast

import httpx
from fastapi import Depends

from cloud_api.config import Settings, get_settings


class TelegramError(RuntimeError):
    """A Bot API call failed or the bot is not configured."""


class TelegramClient:
    """Minimal typed wrapper around the Bot API methods the bot uses."""

    def __init__(
        self,
        token: str,
        *,
        base_url: str = "https://api.telegram.org",
        timeout: float = 10.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        if not token:
            raise TelegramError("TELEGRAM_BOT_TOKEN is not configured")
        self._token = token
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout
        self._http = httpx.Client(base_url=self._base_url, timeout=timeout, transport=transport)

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> TelegramClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def get_me(self) -> dict[str, Any]:
        """Return the bot identity (used by the setup check)."""
        result = self._call("getMe")
        return result if isinstance(result, dict) else {}

    def send_message(
        self,
        chat_id: int | str,
        text: str,
        *,
        reply_markup: dict[str, Any] | None = None,
        disable_preview: bool = True,
    ) -> int:
        """Send one text message and return its message id."""
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "text": text,
            "link_preview_options": {"is_disabled": disable_preview},
        }
        if reply_markup is not None:
            payload["reply_markup"] = reply_markup
        result = self._call("sendMessage", payload)
        if not isinstance(result, dict):
            return 0
        message_id = result.get("message_id")
        return int(message_id) if message_id is not None else 0

    def answer_callback_query(self, callback_query_id: str, text: str | None = None) -> None:
        """Stop the button spinner, optionally with a short notice."""
        payload: dict[str, Any] = {"callback_query_id": callback_query_id}
        if text:
            payload["text"] = text
        self._call("answerCallbackQuery", payload)

    def get_updates(
        self, *, offset: int | None = None, timeout: int = 25, limit: int = 50
    ) -> list[dict[str, Any]]:
        """Long-poll for updates (dev only; production uses the webhook).

        Telegram keeps the request open for up to ``timeout`` seconds when no
        update arrives, so the HTTP timeout must outlive it.
        """
        payload: dict[str, Any] = {
            "timeout": timeout,
            "limit": limit,
            "allowed_updates": ["message", "callback_query"],
        }
        if offset is not None:
            payload["offset"] = offset
        result = self._call("getUpdates", payload, timeout=timeout + 10)
        return cast(list[dict[str, Any]], result if isinstance(result, list) else [])

    def set_webhook(self, url: str, secret_token: str) -> None:
        """Register the public webhook with Telegram, with the secret header."""
        self._call(
            "setWebhook",
            {
                "url": url,
                "secret_token": secret_token,
                "allowed_updates": ["message", "callback_query"],
            },
        )

    def delete_webhook(self) -> None:
        self._call("deleteWebhook")

    def _call(
        self, method: str, payload: dict[str, Any] | None = None, *, timeout: float | None = None
    ) -> Any:
        """POST one Bot API method and return its raw ``result``.

        The result shape depends on the method (an object for ``getMe``, a list
        for ``getUpdates``), so callers narrow it themselves.
        """
        try:
            response = self._http.post(
                f"/bot{self._token}/{method}",
                json=payload or {},
                timeout=timeout if timeout is not None else self._timeout,
            )
        except httpx.HTTPError as exc:
            # Never include the URL: it carries the token.
            raise TelegramError(f"telegram request failed ({type(exc).__name__})") from exc
        if response.status_code >= 400:
            description = ""
            try:
                body = response.json()
                if isinstance(body, dict):
                    description = str(body.get("description") or "")
            except ValueError:
                description = ""
            raise TelegramError(
                f"telegram rejected {method}"
                + (f": {description}" if description else f" (HTTP {response.status_code})")
            )
        try:
            body = response.json()
        except ValueError as exc:
            raise TelegramError(f"telegram returned invalid JSON for {method}") from exc
        if not isinstance(body, dict) or not body.get("ok"):
            raise TelegramError(f"telegram rejected {method}")
        return body.get("result")


def build_telegram_client(settings: Settings) -> TelegramClient:
    """Build a client from settings; raises ``TelegramError`` when unconfigured."""
    return TelegramClient(
        settings.telegram_bot_token.get_secret_value(),
        base_url=settings.telegram_api_base_url,
        timeout=settings.telegram_timeout_seconds,
    )


def get_telegram_client(settings: Settings = Depends(get_settings)) -> Generator[TelegramClient]:
    """Yield a client for one request, then close it."""
    client = build_telegram_client(settings)
    try:
        yield client
    finally:
        client.close()
