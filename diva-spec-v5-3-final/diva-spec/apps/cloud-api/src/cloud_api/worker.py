"""Background store sync loop (TASK-PUB-02).

The watchdog is a single asyncio task started with the app when
``LINK_WATCHDOG_ENABLED`` is set. Each iteration runs in a worker thread because
SQLAlchemy and ``httpx`` are synchronous here. A failure is logged and the loop
continues; the next tick re-checks the link.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable

logger = logging.getLogger("cloud_api.worker")


async def run_store_sync_loop(
    *,
    interval: int,
    tick: Callable[[], None],
    stop: asyncio.Event,
) -> None:
    """Run ``tick`` every ``interval`` seconds until ``stop`` is set."""
    while not stop.is_set():
        try:
            await asyncio.to_thread(tick)
        except Exception:  # noqa: BLE001 - keep the watchdog alive and visible
            logger.exception("store sync tick failed")
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=interval)
