"""Store link health state machine (TASK-PUB-02, DEC-06).

The cloud polls ``GET /gateway/health`` every 15 seconds. Three consecutive
failures (about 45 seconds) open the circuit and the store is ``store_offline``;
three consecutive successes close it. The transition itself is a business rule,
so it lives here in pure Python and the cloud only persists the result.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, cast

LinkStateName = Literal["unknown", "store_online", "store_offline"]

OPEN_AFTER_FAILURES = 3
CLOSE_AFTER_SUCCESSES = 3


@dataclass(frozen=True)
class LinkTransition:
    """The new counters and state after one health signal."""

    state: LinkStateName
    consecutive_failures: int
    consecutive_successes: int
    changed: bool


def next_link_state(
    current: str,
    consecutive_failures: int,
    consecutive_successes: int,
    *,
    healthy: bool,
) -> LinkTransition:
    """Return the link state after one success or failure.

    ``unknown`` is the starting state: a reachable store becomes ``store_online``
    after the same three successes, and an unreachable one becomes
    ``store_offline`` after three failures.
    """
    if healthy:
        successes = consecutive_successes + 1
        failures = 0
        state: str = current if current in ("store_online", "store_offline") else "unknown"
        if state != "store_online" and successes >= CLOSE_AFTER_SUCCESSES:
            state = "store_online"
    else:
        failures = consecutive_failures + 1
        successes = 0
        state = current if current in ("store_online", "store_offline") else "unknown"
        if state != "store_offline" and failures >= OPEN_AFTER_FAILURES:
            state = "store_offline"
    return LinkTransition(
        state=cast(LinkStateName, state),
        consecutive_failures=failures,
        consecutive_successes=successes,
        changed=state != current,
    )
