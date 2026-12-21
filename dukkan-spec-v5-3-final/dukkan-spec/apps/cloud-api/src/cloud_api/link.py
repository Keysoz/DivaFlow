"""Link watchdog: persist store health and open/close the circuit (TASK-PUB-02).

The state machine is pure and lives in ``rules_engine.link`` (DEC-06). This
module only records one health signal, audits transitions and exposes the row.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

from sqlalchemy.orm import Session

from cloud_api.audit import record_audit
from cloud_api.gateway import GatewayClient, GatewayError
from cloud_api.models import LinkState, utcnow
from rules_engine import next_link_state

LinkNotifier = Callable[[LinkState], None]


def get_link_state(db: Session) -> LinkState:
    """Return the singleton row, creating the default when it is missing."""
    row = db.get(LinkState, 1)
    if row is None:
        row = LinkState(id=1)
        db.add(row)
        db.commit()
    return row


def record_link_health(
    db: Session,
    *,
    healthy: bool,
    detail: str | None = None,
    now: datetime | None = None,
    notify: LinkNotifier | None = None,
) -> LinkState:
    """Apply one health signal and return the updated link state.

    ``notify`` runs after the commit, only when the state actually changed, so
    a failed alert can never roll back the recorded health.
    """
    checked_at = now or utcnow()
    row = get_link_state(db)
    transition = next_link_state(
        row.state,
        row.consecutive_failures,
        row.consecutive_successes,
        healthy=healthy,
    )
    row.state = transition.state
    row.consecutive_failures = transition.consecutive_failures
    row.consecutive_successes = transition.consecutive_successes
    row.last_check_at = checked_at
    row.updated_at = checked_at
    row.detail = detail
    if healthy:
        row.last_success_at = checked_at
    else:
        row.last_failure_at = checked_at
    if transition.changed:
        row.changed_at = checked_at
        record_audit(
            db,
            actor="system",
            action="store.link_opened"
            if transition.state == "store_online"
            else "store.link_closed",
            target="store",
            detail=detail,
        )
    db.commit()
    if transition.changed and notify is not None:
        notify(row)
    return row


def check_link(
    db: Session,
    client: GatewayClient,
    *,
    now: datetime | None = None,
    notify: LinkNotifier | None = None,
) -> LinkState:
    """Probe ``GET /gateway/health`` and record the result."""
    try:
        client.health()
    except GatewayError as exc:
        return record_link_health(db, healthy=False, detail=str(exc)[:500], now=now, notify=notify)
    except Exception as exc:  # noqa: BLE001 - any probe failure means the link is down
        return record_link_health(db, healthy=False, detail=str(exc)[:500], now=now, notify=notify)
    return record_link_health(db, healthy=True, now=now, notify=notify)
