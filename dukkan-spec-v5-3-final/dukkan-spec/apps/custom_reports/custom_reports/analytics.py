"""Dukkan Overview data (DEC-139).

Two read-only endpoints behind the dashboard custom block:

* ``get_overview`` returns the five KPI values, the four alert counts and the
  caller's capabilities in one round trip.
* ``get_chart`` returns one analytics panel, reusing the existing Dashboard
  Chart definitions and the Accounts Receivable report.

Money never leaves this module as a float: values are ``Decimal`` strings and
the browser only formats them. Every block is gated by the caller's DocType
permission, and a missing permission yields ``None`` (hidden), never a zero
that looks like real data.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

import frappe
from frappe import _
from frappe.utils import get_system_timezone, getdate, now_datetime

from custom_reports.low_stock_data import SELLABLE_PREFIXES, load_rows, sellable_warehouses
from rules_engine.clock import cairo_now
from rules_engine.daily_summary import business_date
from rules_engine.dashboard import DateRange, chart_interval, delta_percent, resolve_range

MONEY = Decimal("0.01")

# key -> (Dashboard Chart, permission DocType, panel kind)
CHART_KEYS: dict[str, tuple[str | None, str, str]] = {
    "sales_trend": ("Dukkan Sales Trend", "Sales Invoice", "bar"),
    "sales_by_item_group": ("Dukkan Sales by Item Group", "Sales Invoice", "donut"),
    "payment_modes": ("Dukkan Payments by Mode", "Payment Entry", "donut"),
    "top_customers": ("Dukkan Top Customers", "Sales Invoice", "list"),
    "top_suppliers": ("Dukkan Top Suppliers", "Purchase Invoice", "list"),
    "receivables_ageing": (None, "Sales Invoice", "list"),
}

# The ageing buckets come from the Accounts Receivable report (translated
# labels, language-independent sums); see _ageing_panel.


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------


def _decimal(value: Any) -> Decimal:
    return Decimal(str(value if value is not None else 0))


def _money(value: Any) -> str:
    return f"{_decimal(value).quantize(MONEY, rounding=ROUND_HALF_UP):.2f}"


def _count(value: Any) -> int:
    return int(_decimal(value))


def _scalar(query: str, values: tuple[Any, ...]) -> Decimal:
    rows = frappe.db.sql(query, values)
    return _decimal(rows[0][0]) if rows else Decimal(0)


def _range(start: str, end: str) -> DateRange:
    """Validate the two dates the browser sent (the preset is a UI detail)."""
    try:
        resolved = resolve_range("custom", getdate(), getdate(start), getdate(end))
    except ValueError as error:
        frappe.throw(str(error), frappe.ValidationError)
    return resolved


def _resolved(preset: str, start: str | None, end: str | None) -> DateRange:
    """Resolve a named preset server-side; the browser never computes dates.

    The preset is validated by the pure rule, so an unknown value is an error
    and a custom range keeps the same one-year limit as every other caller.
    """
    try:
        return resolve_range(
            preset,
            _today(),
            getdate(start) if start else None,
            getdate(end) if end else None,
        )
    except ValueError as error:
        frappe.throw(str(error), frappe.ValidationError)


def _today() -> date:
    """The trading date in the store's timezone, not the container's UTC date."""
    return business_date(datetime.now(UTC), get_system_timezone() or "Africa/Cairo")


def _company(company: str | None) -> tuple[str, list[str]]:
    allowed = frappe.get_list("Company", pluck="name", limit_page_length=0, order_by="name asc")
    default = (
        frappe.defaults.get_user_default("company")
        or frappe.db.get_single_value("Global Defaults", "default_company")
        or (allowed[0] if allowed else None)
    )
    chosen = (company or default or "").strip()
    if not chosen:
        frappe.throw(_("No company is configured for this site."), frappe.ValidationError)
    if allowed and chosen not in allowed:
        frappe.throw(
            _("You do not have access to company {0}.").format(chosen),
            frappe.PermissionError,
        )
    return chosen, list(allowed) or [chosen]


def _currency(company: str) -> str:
    return frappe.db.get_value("Company", company, "default_currency") or "EGP"


def _kpi(value: Any, previous: Any = None, kind: str = "money") -> dict[str, Any]:
    """One KPI card, with an honest delta only when a previous value exists."""
    current = _decimal(value)
    payload: dict[str, Any] = {
        "kind": kind,
        "value": _money(current) if kind == "money" else str(_count(current)),
        "previous": None,
        "delta_percent": None,
        "delta_direction": None,
    }
    if previous is not None:
        before = _decimal(previous)
        payload["previous"] = _money(before) if kind == "money" else str(_count(before))
        change = delta_percent(current, before)
        if change is not None:
            payload["delta_percent"] = f"{change:.1f}"
            payload["delta_direction"] = "up" if change > 0 else "down" if change < 0 else "flat"
    return payload


# --------------------------------------------------------------------------
# metrics
# --------------------------------------------------------------------------


def _sales_total(company: str, start: date, end: date) -> Decimal:
    return _scalar(
        """select coalesce(sum(base_grand_total), 0) from `tabSales Invoice`
        where docstatus = 1 and company = %s and posting_date between %s and %s""",
        (company, start, end),
    )


def _active_customers(company: str, start: date, end: date) -> Decimal:
    return _scalar(
        """select count(distinct customer) from `tabSales Invoice`
        where docstatus = 1 and company = %s and posting_date between %s and %s
        and ifnull(customer, '') != ''""",
        (company, start, end),
    )


def _stock_value(company: str) -> Decimal:
    return _scalar(
        """select coalesce(sum(b.stock_value), 0)
        from `tabBin` b inner join `tabWarehouse` w on w.name = b.warehouse
        where w.company = %s and w.is_group = 0 and w.disabled = 0""",
        (company,),
    )


def _receivables(company: str) -> Decimal:
    return _scalar(
        """select coalesce(sum(outstanding_amount), 0) from `tabSales Invoice`
        where docstatus = 1 and company = %s and ifnull(outstanding_amount, 0) != 0""",
        (company,),
    )


def _unbilled_receipts(company: str) -> int:
    return _count(
        _scalar(
            """select count(*) from `tabPurchase Receipt`
            where docstatus = 1 and company = %s and status = 'To Bill'""",
            (company,),
        )
    )


def _overdue_invoices(company: str, today: date) -> int:
    """Overdue sales invoices; the same set the linked filtered list shows."""
    return _count(
        _scalar(
            """select count(*) from `tabSales Invoice`
            where docstatus = 1 and company = %s and outstanding_amount > 0
            and due_date is not null and due_date < %s""",
            (company, today),
        )
    )


def _pending_approvals() -> int:
    return _count(
        _scalar(
            """select count(*) from `tabDukkan Override Approval`
            where status = 'Pending' and ifnull(used, 0) = 0
            and (expires_at is null or expires_at > %s)""",
            (now_datetime(),),
        )
    )


def _low_stock() -> tuple[int, str | None]:
    """The low-stock count and, when the site has no store warehouse, why.

    A site without Main Inventory / Shop cannot answer "is stock low?".
    Returning a bare 0 there would look like an all-clear, so the caller shows
    the configuration message instead (AGENTS: nothing is silently swallowed).
    """
    warehouses = sellable_warehouses()
    if not warehouses:
        return 0, _("No store warehouse matches {0}; low-stock alerts cannot run.").format(
            ", ".join(SELLABLE_PREFIXES)
        )
    return len(load_rows(warehouses)), None


# --------------------------------------------------------------------------
# endpoints
# --------------------------------------------------------------------------


@frappe.whitelist()
def get_overview(
    preset: str = "this_month",
    start: str | None = None,
    end: str | None = None,
    company: str | None = None,
) -> dict[str, Any]:
    """KPIs, alerts and capabilities for one range and company."""
    resolved = _resolved(preset, start, end)
    chosen, companies = _company(company)
    today = _today()

    can = {
        "sales": bool(frappe.has_permission("Sales Invoice", "read")),
        "purchasing": bool(frappe.has_permission("Purchase Invoice", "read")),
        "inventory": bool(
            frappe.has_permission("Bin", "read") and frappe.has_permission("Item", "read")
        ),
        "accounts": bool(frappe.has_permission("Payment Entry", "read")),
        "approvals": bool(frappe.has_permission("Dukkan Override Approval", "read")),
        # The Dukkan settings page is System Manager only (its Page record).
        "settings": "System Manager" in frappe.get_roles(frappe.session.user),
    }

    sales_today = sales_yesterday = None
    sales_range = sales_previous = None
    customers_now = customers_before = None
    receivables = stock_value = None

    if can["sales"]:
        yesterday = today - timedelta(days=1)
        previous = resolved.previous()
        sales_today = _sales_total(chosen, today, today)
        sales_yesterday = _sales_total(chosen, yesterday, yesterday)
        sales_range = _sales_total(chosen, resolved.start, resolved.end)
        sales_previous = _sales_total(chosen, previous.start, previous.end)
        customers_now = _active_customers(chosen, resolved.start, resolved.end)
        customers_before = _active_customers(chosen, previous.start, previous.end)
        receivables = _receivables(chosen)

    if can["inventory"]:
        stock_value = _stock_value(chosen)

    warnings: list[str] = []
    low_stock = None
    if can["inventory"]:
        low_stock, low_stock_warning = _low_stock()
        if low_stock_warning:
            warnings.append(low_stock_warning)

    alerts: dict[str, int | None] = {
        "unbilled_receipts": _unbilled_receipts(chosen) if can["purchasing"] else None,
        "low_stock": low_stock,
        "overdue_invoices": _overdue_invoices(chosen, today) if can["sales"] else None,
        "pending_approvals": _pending_approvals() if can["approvals"] else None,
    }

    kpis: dict[str, dict[str, Any] | None] = {
        "sales_today": _kpi(sales_today, sales_yesterday) if sales_today is not None else None,
        "sales_range": _kpi(sales_range, sales_previous) if sales_range is not None else None,
        "stock_value": _kpi(stock_value) if stock_value is not None else None,
        "active_customers": _kpi(customers_now, customers_before, kind="count")
        if customers_now is not None
        else None,
        "receivables": _kpi(receivables) if receivables is not None else None,
    }

    return {
        "generated_at": cairo_now().isoformat(),
        "currency": _currency(chosen),
        "company": {"name": chosen, "label": chosen},
        "companies": companies,
        "range": {
            "start": resolved.start.isoformat(),
            "end": resolved.end.isoformat(),
            "days": resolved.days,
        },
        "can": can,
        "kpis": kpis,
        "alerts": alerts,
        "warnings": warnings,
    }


@frappe.whitelist()
def get_chart(key: str, start: str, end: str, company: str | None = None) -> dict[str, Any]:
    """One analytics panel, from the stored chart definition or the report."""
    if key not in CHART_KEYS:
        frappe.throw(_("Unknown chart {0}.").format(key), frappe.ValidationError)

    chart_name, doctype, kind = CHART_KEYS[key]
    if not frappe.has_permission(doctype, "read"):
        frappe.throw(_("Not permitted"), frappe.PermissionError)

    resolved = _range(start, end)
    chosen, _companies = _company(company)

    if key == "receivables_ageing":
        return _ageing_panel(chosen, resolved)

    if chart_name is None:  # pragma: no cover - defensive, keys are checked above
        frappe.throw(_("Unknown chart {0}.").format(key), frappe.ValidationError)

    # `dashboard_chart.get` replaces the stored filters with whatever it is
    # given, so the chart's own conditions (for example "Receive" payments
    # with a mode, or no returns) must be passed back explicitly. Replacing
    # them silently pulled supplier payments into the Payment Modes panel.
    chart_doc = frappe.get_doc("Dashboard Chart", chart_name)
    stored = frappe.parse_json(chart_doc.filters_json) or []
    filters = [list(row) for row in stored if isinstance(row, (list, tuple))]
    filters.extend(
        [
            [
                doctype,
                "posting_date",
                "between",
                [resolved.start.isoformat(), resolved.end.isoformat()],
            ],
            [doctype, "company", "=", chosen],
        ]
    )
    timespan = None
    interval = None
    if kind == "bar":
        timespan = "Select Date Range"
        interval = chart_interval(resolved)

    data = frappe.get_attr("frappe.desk.doctype.dashboard_chart.dashboard_chart.get")(
        chart_name=chart_name,
        filters=filters,
        timespan=timespan,
        time_interval=interval,
        from_date=resolved.start.isoformat(),
        to_date=resolved.end.isoformat(),
    )
    # ERPNext's group-by charts return None when no rows fall in the range.
    # Render an empty panel instead of failing the whole chart request.
    if not data:
        data = {"labels": [], "datasets": []}
    return _panel(kind, data)


def _panel(kind: str, data: Any) -> dict[str, Any]:
    data = data or {}
    labels = ["" if label is None else str(label) for label in (data.get("labels") or [])]
    datasets = []
    for dataset in data.get("datasets") or []:
        values = [_decimal(value) for value in (dataset.get("values") or [])]
        datasets.append(
            {
                "name": str(dataset.get("name") or ""),
                "values": [f"{value:.2f}" for value in values],
            }
        )
    total = sum(
        (Decimal(value) for dataset in datasets for value in dataset["values"]),
        Decimal(0),
    )
    return {
        "type": kind,
        "labels": labels,
        "datasets": datasets,
        "total": f"{total:.2f}",
    }


def _ageing_panel(company: str, resolved: DateRange) -> dict[str, Any]:
    """The Accounts Receivable report's own ageing, summed per bucket.

    The report is the canonical, GL-reconciled source; the dashboard only
    aggregates its ageing columns into one row per bucket. Two details matter:

    * the bucket labels are translated by ERPNext, so they are never matched
      by text; the report's ``range0`` … ``range5`` columns are summed by
      position and the chart's labels are used only for display;
    * only money the customer owes counts as a receivable. Unallocated
      advances and credits appear as negative ageing values in the report;
      adding them would print a negative "receivables" total, so they are
      reported separately as ``credits``.

    A missing chart or a caller without the Accounts report permission yields
    an empty panel instead of an error on the whole dashboard.
    """
    empty = {
        "type": "list",
        "labels": [],
        "datasets": [],
        "total": "0.00",
        "credits": "0.00",
        "permitted": False,
    }
    try:
        chart = frappe.get_doc("Dashboard Chart", "Dukkan Receivables Ageing")
        filters = dict(frappe.parse_json(chart.filters_json) or {})
        filters.update({"company": company, "report_date": resolved.end.isoformat()})
        result = frappe.get_attr("frappe.desk.query_report.run")(
            report_name="Accounts Receivable", filters=filters
        )
    except (frappe.DoesNotExistError, frappe.PermissionError):
        return empty

    result = result or {}
    chart_data = (result.get("chart") or {}).get("data") or {}
    labels = [str(label) for label in (chart_data.get("labels") or [])]
    rows = [row for row in (result.get("result") or []) if isinstance(row, dict)]
    totals: list[Decimal] = []
    credits = Decimal(0)
    for index in range(len(labels)):
        field = f"range{index}"
        amount = Decimal(0)
        for row in rows:
            value = _decimal(row.get(field))
            if value < 0:
                credits += -value
            else:
                amount += value
        totals.append(amount)

    ordered = [(label, total) for label, total in zip(labels, totals, strict=False) if total != 0]
    total = sum((amount for _label, amount in ordered), Decimal(0))
    return {
        "type": "list",
        "labels": [label for label, _amount in ordered],
        "datasets": [
            {
                "name": _("Receivables Ageing"),
                "values": [f"{amount:.2f}" for _label, amount in ordered],
            }
        ],
        "total": f"{total:.2f}",
        "credits": f"{credits:.2f}",
        "permitted": True,
    }
