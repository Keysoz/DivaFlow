"""The 21:00 Africa/Cairo daily summary (DEC-126).

The owner chose the four numbers: today's sales total, the invoice count, the
cash collected, and how many items are low or out. The store computes them; the
cloud schedules and speaks at 21:00 in the store's timezone, once per trading
date. A failed send is retried on the next tick, and a restart after 21:00 does
not repeat a summary that already left.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation

from sqlalchemy.orm import Session

from cloud_api.gateway import GatewayClient
from cloud_api.i18n import t
from cloud_api.models import DailySummaryState, utcnow
from cloud_api.schemas import DailySummaryCheckOut, DailySummaryOut, GatewayDailySummary
from rules_engine.daily_summary import business_date, summary_due

OwnerSender = Callable[[str], bool]


def _as_utc(value: datetime) -> datetime:
    """Treat a timestamp read back from SQLite as UTC when it has no zone."""
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _money(value: str) -> str:
    """Render a decimal string with two decimals, never as a float."""
    try:
        return f"{Decimal(value):,.2f}"
    except (InvalidOperation, ValueError):
        return value


def build_alert_text(report: GatewayDailySummary, *, language: str = "ar") -> str:
    """Build the owner message for one trading day."""
    lines = [
        t("alert.daily_summary", language, date=report.business_date),
        t(
            "alert.daily_summary_sales",
            language,
            total=_money(report.sales_total),
            currency=report.currency,
        ),
        t("alert.daily_summary_invoices", language, count=report.invoice_count),
        t(
            "alert.daily_summary_cash",
            language,
            total=_money(report.cash_collected),
            currency=report.currency,
        ),
        t("alert.daily_summary_low", language, count=report.low_stock_count),
        t("alert.daily_summary_out", language, count=report.out_of_stock_count),
    ]
    if report.return_count:
        lines.insert(
            3,
            t(
                "alert.daily_summary_returns",
                language,
                count=report.return_count,
                total=_money(report.return_total),
                currency=report.currency,
            ),
        )
    return "\n".join(lines)


def check_daily_summary(
    db: Session,
    client: GatewayClient,
    *,
    now: datetime | None = None,
    language: str = "ar",
    hour: int = 21,
    send: OwnerSender | None = None,
) -> DailySummaryCheckOut:
    """Send the day's summary when it is due, and record what left.

    ``send`` receives one already-translated message and returns whether it
    left. ``business_date`` is only advanced on a successful send, so a failure
    is retried on the next tick; before ``hour`` the store is not polled at all.
    """
    moment = now or utcnow()
    today = business_date(moment)

    row = db.get(DailySummaryState, 1)
    if row is None:
        row = DailySummaryState(id=1)
        db.add(row)

    last_sent = _parse_date(row.business_date)
    due = summary_due(now=moment, last_sent_date=last_sent, hour=hour)
    if not due:
        db.commit()
        return DailySummaryCheckOut(
            checked_at=moment,
            business_date=today.isoformat(),
            due=False,
            currency=row.currency,
            sales_total=row.sales_total,
            invoice_count=row.invoice_count,
            cash_collected=row.cash_collected,
            low_stock_count=row.low_stock_count,
            out_of_stock_count=row.out_of_stock_count,
        )

    report = client.daily_summary()
    row.currency = report.currency
    row.sales_total = report.sales_total
    row.invoice_count = report.invoice_count
    row.return_count = report.return_count
    row.cash_collected = report.cash_collected
    row.low_stock_count = report.low_stock_count
    row.out_of_stock_count = report.out_of_stock_count
    row.updated_at = moment

    sent = 0
    if send is not None and send(build_alert_text(report, language=language)):
        row.business_date = report.business_date
        row.sent_at = moment
        sent = 1
    db.commit()

    return DailySummaryCheckOut(
        checked_at=moment,
        business_date=report.business_date,
        due=True,
        sent=sent,
        currency=report.currency,
        sales_total=report.sales_total,
        invoice_count=report.invoice_count,
        cash_collected=report.cash_collected,
        low_stock_count=report.low_stock_count,
        out_of_stock_count=report.out_of_stock_count,
    )


def current_daily_summary(db: Session) -> DailySummaryOut:
    """Return the last daily summary the cloud recorded, for the admin screen."""
    row = db.get(DailySummaryState, 1)
    if row is None:
        return DailySummaryOut(
            business_date=None,
            currency="",
            sales_total="0",
            invoice_count=0,
            return_count=0,
            cash_collected="0",
            low_stock_count=0,
            out_of_stock_count=0,
            sent_at=None,
            updated_at=None,
        )
    return DailySummaryOut(
        business_date=row.business_date or None,
        currency=row.currency,
        sales_total=row.sales_total,
        invoice_count=row.invoice_count,
        return_count=row.return_count,
        cash_collected=row.cash_collected,
        low_stock_count=row.low_stock_count,
        out_of_stock_count=row.out_of_stock_count,
        sent_at=_as_utc(row.sent_at) if row.sent_at else None,
        updated_at=_as_utc(row.updated_at) if row.updated_at else None,
    )


def _parse_date(value: str) -> date | None:
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        return None
