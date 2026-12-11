"""Large-document polling and owner alerts (DEC-123).

The owner wants to hear when a single **submitted Sales Invoice** crosses
50,000. The store reads ERPNext and applies the threshold (``rules_engine``);
the cloud remembers what it has already reported and decides whether to speak,
exactly like the low-stock split in ``cloud_api.stock``.

Each document type keeps its own cursor (``large_documents:<doctype>``). That
avoids the trap a single merged cursor would create: a Purchase Receipt moving
the cursor past an older Sales Invoice that the page limit had not reached yet.
The first poll for a type only seeds its cursor, so switching a feed on never
dumps history into Telegram. Every later poll drops anything already in
``document_alerts`` (unique on ``(doctype, name)``) and advances the cursor only
after a message actually left — a failed send is retried on the next run.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation

from sqlalchemy import select
from sqlalchemy.orm import Session

from cloud_api.gateway import GatewayClient
from cloud_api.i18n import t
from cloud_api.models import AlertCursor, DocumentAlert, utcnow
from cloud_api.schemas import (
    DocumentAlertOut,
    GatewayLargeDocument,
    LargeDocumentCheckOut,
)

WATCHED_DOCTYPES = ("Sales Invoice", "Purchase Receipt")
CURSOR_PREFIX = "large_documents:"
# One message stays readable and inside Telegram's 4096-character cap.
MAX_ALERT_LINES = 10

DOCTYPE_KEYS = {
    "Sales Invoice": "document.sales_invoice",
    "Purchase Receipt": "document.purchase_receipt",
}

OwnerSender = Callable[[str], bool]


def _as_utc(value: datetime) -> datetime:
    """Treat a timestamp read back from SQLite as UTC when it has no zone."""
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _cursor_kind(doctype: str) -> str:
    return CURSOR_PREFIX + doctype


def _doctype_label(doctype: str, language: str) -> str:
    key = DOCTYPE_KEYS.get(doctype)
    return t(key, language) if key else doctype


def _money(value: str) -> str:
    """Render an ERPNext amount with exactly two decimals, without floats."""
    try:
        amount = Decimal(value)
    except InvalidOperation:
        return value
    if not amount.is_finite():
        return value
    return format(amount.quantize(Decimal("0.01")), "f")


def _document_line(document: GatewayLargeDocument, language: str) -> str:
    party = document.party_name or document.party or "—"
    return t(
        "alert.large_document_line",
        language,
        doctype=_doctype_label(document.doctype, language),
        name=document.name,
        party=party,
        total=_money(document.total),
        currency=document.currency,
        date=document.posting_date or "—",
    )


def build_alert_text(
    documents: list[GatewayLargeDocument], *, total: int, language: str = "ar"
) -> str:
    """Build one owner message listing the documents that just crossed the line."""
    header = t("alert.large_document", language, count=total)
    lines = [_document_line(document, language) for document in documents[:MAX_ALERT_LINES]]
    if total > len(lines):
        lines.append(t("alert.large_document_more", language, count=total - len(lines)))
    return header + "\n\n" + "\n\n".join(lines)


def _cursor_row(db: Session, doctype: str) -> AlertCursor | None:
    return db.scalar(select(AlertCursor).where(AlertCursor.kind == _cursor_kind(doctype)))


def _poll_doctype(
    db: Session,
    client: GatewayClient,
    doctype: str,
    *,
    moment: datetime,
    language: str,
    send: OwnerSender | None,
    known: set[tuple[str, str]],
) -> tuple[int, int, bool]:
    """Poll one document type; return ``(scanned, alerted, seeded)``."""
    state = _cursor_row(db, doctype)
    page = client.large_documents(doctype=doctype, since=state.cursor if state else None)

    if doctype not in page.thresholds:
        # The store has this feed switched off; leave any old cursor untouched.
        return 0, 0, False

    if state is None:
        # Seed silently: the newest row becomes the starting point, so enabling
        # the alert never reports history. The next poll reports only new rows.
        db.add(AlertCursor(kind=_cursor_kind(doctype), cursor=page.cursor, updated_at=moment))
        db.commit()
        return len(page.documents), 0, True

    fresh = [
        document for document in page.documents if (document.doctype, document.name) not in known
    ]
    if not fresh:
        if page.cursor and page.cursor > (state.cursor or ""):
            state.cursor = page.cursor
            state.updated_at = moment
            db.commit()
        return len(page.documents), 0, False

    alerted = 0
    if send is not None and send(build_alert_text(fresh, total=len(fresh), language=language)):
        for document in fresh:
            db.add(
                DocumentAlert(
                    doctype=document.doctype,
                    name=document.name,
                    party=document.party,
                    party_name=document.party_name,
                    total=document.total,
                    currency=document.currency,
                    posting_date=document.posting_date,
                    posting_time=document.posting_time,
                    modified=document.modified,
                    alerted_at=moment,
                )
            )
            known.add((document.doctype, document.name))
        alerted = len(fresh)
        if page.cursor and page.cursor > (state.cursor or ""):
            state.cursor = page.cursor
        state.updated_at = moment
        db.commit()

    return len(page.documents), alerted, False


def check_documents(
    db: Session,
    client: GatewayClient,
    *,
    now: datetime | None = None,
    language: str = "ar",
    send: OwnerSender | None = None,
) -> LargeDocumentCheckOut:
    """Poll every watched document type, report anything new, remember it.

    ``send`` receives one already-translated message and returns whether it
    left. A cursor only advances on a successful send, so nothing is lost while
    Telegram is unconfigured or down.
    """
    moment = now or utcnow()
    known = {(row.doctype, row.name) for row in db.scalars(select(DocumentAlert))}

    scanned = 0
    alerted = 0
    seeded = False
    for doctype in WATCHED_DOCTYPES:
        count, spoke, was_seeded = _poll_doctype(
            db,
            client,
            doctype,
            moment=moment,
            language=language,
            send=send,
            known=known,
        )
        scanned += count
        alerted += spoke
        seeded = seeded or was_seeded

    return LargeDocumentCheckOut(checked_at=moment, scanned=scanned, alerted=alerted, seeded=seeded)


def list_documents(db: Session, *, limit: int = 100) -> list[DocumentAlertOut]:
    """Return the most recently reported documents, newest first."""
    rows = db.scalars(
        select(DocumentAlert).order_by(DocumentAlert.id.desc()).limit(max(1, min(limit, 500)))
    ).all()
    return [
        DocumentAlertOut(
            doctype=row.doctype,
            name=row.name,
            party=row.party,
            party_name=row.party_name,
            total=row.total,
            currency=row.currency,
            posting_date=row.posting_date,
            posting_time=row.posting_time,
            modified=row.modified,
            alerted_at=_as_utc(row.alerted_at) if row.alerted_at else None,
        )
        for row in rows
    ]
