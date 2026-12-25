"""Background loops: the store watchdog and the low-stock poller (PUB-02, ENH-I-02).

Each loop is one asyncio task started with the app. Work runs in a worker
thread because SQLAlchemy and ``httpx`` are synchronous here. A failure is
logged and the loop continues; the next tick retries.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable

logger = logging.getLogger("cloud_api.worker")


async def run_periodic_loop(
    *,
    interval: float,
    tick: Callable[[], object],
    stop: asyncio.Event,
    name: str = "periodic",
) -> None:
    """Run ``tick`` every ``interval`` seconds until ``stop`` is set."""
    while not stop.is_set():
        try:
            await asyncio.to_thread(tick)
        except Exception:  # noqa: BLE001 - keep the loop alive and visible
            logger.exception("%s tick failed", name)
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=interval)
